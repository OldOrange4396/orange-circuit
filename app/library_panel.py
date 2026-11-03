"""主窗口右侧设备库面板：通用设备库 / 项目设备库两个选项卡 + 选中设备预览。"""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPlainTextEdit, QTabWidget, QTreeWidget,
                               QVBoxLayout, QWidget)

from .db import plug_display_name
from .device_dialog import NewDeviceDialog, fill_device_tree
from . import i18n


class LibraryPanel(QWidget):
    """右侧停靠的设备库：两个库并排为选项卡，双击设备打开配置。"""

    edit_requested = Signal(int)     # 双击/新建后：打开设备库配置
    library_changed = Signal()       # 设备库内容变化（新增/复制/删除）

    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 4, 4, 4)
        self.search = QLineEdit()
        self.search.setPlaceholderText(i18n.tr("搜索名称 / 物料型号"))
        self.tabs = QTabWidget()
        self.trees = {}
        for scope, label in (("global", "通用设备库"), ("project", "项目设备库")):
            tree = QTreeWidget()
            tree.setHeaderHidden(True)
            # 支持按住 Ctrl / Shift 多选，便于一次删除多个设备
            tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            tree.itemSelectionChanged.connect(self._preview)
            tree.itemDoubleClicked.connect(self._double_click)
            # 设备树右键菜单：快速新增/编辑/复制/删除设备
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            tree.customContextMenuRequested.connect(
                lambda pos, t=tree, s=scope: self._tree_menu(pos, t, s))
            self.tabs.addTab(tree, i18n.tr(label))
            self.trees[scope] = tree
        self.labels = {"global": "通用设备库", "project": "项目设备库"}
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        v.addWidget(self.search)
        v.addWidget(self.tabs, 3)
        v.addWidget(self.preview, 2)
        v.addWidget(QLabel(i18n.tr("双击设备可打开配置")))

        self.search.textChanged.connect(lambda *_: self.refresh())
        self.tabs.currentChanged.connect(self._preview)
        self.refresh()

    def set_db(self, db):
        self.db = db
        self.refresh()

    def _active_tree(self):
        tree = self.tabs.currentWidget()
        return tree if isinstance(tree, QTreeWidget) else self.trees["project"]

    def refresh(self):
        devices = self.db.list_devices(self.search.text().strip())
        cur = self._current_id()
        for scope, tree in self.trees.items():
            scoped = [d for d in devices if d.get("scope", "project") == scope]
            fill_device_tree(tree, scoped, cur, scope=scope)
            # 页签显示“库名（设备数）”：模板走 trf，切换语言后重建即可双语来回
            self.tabs.setTabText(
                self.tabs.indexOf(tree),
                i18n.trf("{label}（{n}）", label=i18n.tr(self.labels[scope]),
                         n=len(scoped)))
        self._preview()

    def _current_id(self):
        item = self._active_tree().currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        return data if isinstance(data, int) else None

    def _preview(self, *_):
        did = self._current_id()
        dev = self.db.get_device_full(did) if did is not None else None
        if dev is None:
            self.preview.setPlainText("")
            return
        lines = [f"{dev['name']}    {dev['part_number']}"]
        for conn in dev["connectors"]:
            wire = conn.get("model_wire") or ""
            name = plug_display_name(conn.get("model"), conn.get("plug_no")) \
                or i18n.tr("（未命名）")
            if wire:
                name += i18n.trf("（线束端 {wire}）", wire=wire)
            lines.append(name + i18n.trf("（{n} 针）:", n=len(conn["pins"])))
            for p in conn["pins"]:
                lines.append(f"  {p['number']:<6} {p['name']:<8} {p['description']}")
        self.preview.setPlainText("\n".join(lines))

    def _double_click(self, item, col=0):
        did = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if isinstance(did, int):
            self.edit_requested.emit(did)

    def _tree_menu(self, pos, tree, scope):
        item = tree.itemAt(pos)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        # 右键点在已多选的设备上时，按整个多选批量处理；否则只处理右键的那一台
        selected = [it.data(0, Qt.ItemDataRole.UserRole) for it in tree.selectedItems()]
        selected = [i for i in selected if isinstance(i, int)]
        targets = selected if isinstance(data, int) and data in selected else (
            [data] if isinstance(data, int) else [])
        menu = QMenu(self)
        act_new = act_open = act_copy = act_del = None
        lib_label = "通用设备库" if scope == "global" else "项目设备库"
        if isinstance(data, int):
            # 具体设备节点
            act_open = menu.addAction(i18n.tr("打开配置…"))
            act_copy = menu.addAction(i18n.tr("复制设备…"))
            act_del = menu.addAction(
                i18n.trf("删除所选设备（{n} 个）", n=len(targets))
                if len(targets) > 1 else i18n.tr("删除设备"))
            menu.addSeparator()
            act_new = menu.addAction(
                i18n.trf("{lib}：新增设备…", lib=i18n.tr(lib_label)))
        else:
            act_new = menu.addAction(
                i18n.trf("{lib}：新增设备…", lib=i18n.tr(lib_label)))
        chosen = menu.exec(tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_new:
            dlg = NewDeviceDialog(self.db, self, scope=scope)
            if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
                return
            self.refresh()
            self.library_changed.emit()
            self.edit_requested.emit(dlg.created_device_id)
        elif chosen is act_open:
            self.edit_requested.emit(data)
        elif chosen is act_copy:
            new_id = self.db.copy_device(data)
            self.refresh()
            self.library_changed.emit()
            if new_id is not None:
                self.edit_requested.emit(new_id)
        elif chosen is act_del:
            self._delete_devices(targets)

    def _delete_device(self, device_id):
        """右键直接删除单台设备（无需先打开设备库管理对话框）。"""
        self._delete_devices([device_id])

    def _delete_devices(self, device_ids):
        """批量删除设备：一次确认，逐台清理插头/引脚/附件。"""
        ids = [d for d in (device_ids or []) if isinstance(d, int)]
        if not ids:
            return
        tip = (i18n.trf("确定要删除所选 {n} 个设备吗？此操作不可恢复。", n=len(ids))
               if len(ids) > 1 else i18n.tr("确定要删除该设备吗？此操作不可恢复。"))
        reply = QMessageBox.question(self, i18n.tr("删除设备"), tip,
                                     QMessageBox.StandardButton.Yes |
                                     QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        for did in ids:
            self.db.delete_device(did)
        self.refresh()
        self.library_changed.emit()
