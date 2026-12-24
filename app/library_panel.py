"""主窗口右侧设备库面板和当前图纸缩略图。"""
import sqlite3

from PySide6.QtCore import QRectF, QSettings, QSize, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFrame,
                               QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu,
                               QMessageBox, QPushButton, QSplitter, QTabWidget, QToolButton,
                               QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from .device_dialog import (CategoryManagerDialog, NewDeviceDialog, _delete_category,
                            _prompt_new_subcategory, _rename_category, device_type_catalog,
                            fill_device_tree, make_device_usage_filter, mark_synced_conflicts)
from .branch_tree import SIDEBAR_INDENT, BranchTree, iter_tree_items
from .layout_state import remember_splitter
from .project_device_sync import confirm_called_device_sync, make_device_library_pages
from . import category_icons, category_presentation, drawing_icons, i18n


THUMBNAIL_VISIBLE_KEY = "ui/library_thumbnail_visible"


class _CopyConflictDialog(QDialog):
    """目标库同名冲突：复制为副本 / 跳过，可勾选“全部按此处理”。"""

    def __init__(self, name, parent=None):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("设备库复制"))
        self._choice = "skip"
        v = QVBoxLayout(self)
        tip = QLabel(i18n.trf(
            "目标库已存在同名设备“{name}”，是否复制为副本？", name=name))
        tip.setWordWrap(True)
        v.addWidget(tip)
        self.chk_all = QCheckBox(i18n.tr("全部按此处理"))
        v.addWidget(self.chk_all)
        btns = QDialogButtonBox()
        self.btn_rename = btns.addButton(
            i18n.tr("复制为副本"), QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_skip = btns.addButton(
            i18n.tr("跳过"), QDialogButtonBox.ButtonRole.RejectRole)
        self.btn_rename.setDefault(True)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        v.addWidget(btns)
        self.btn_rename.clicked.connect(lambda: setattr(self, "_choice", "rename"))

    def choice(self):
        return self._choice

    def all_checked(self):
        return bool(self.chk_all.isChecked())


class _DrawingThumbnail(QFrame):
    def __init__(self, scene, parent=None):
        super().__init__(parent)
        self.scene = scene
        self.setObjectName("schematicThumbnail")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumHeight(96)
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.setInterval(120)
        self._update_timer.timeout.connect(self.update)
        scene.changed.connect(self._schedule_update)

    def _schedule_update(self, *_):
        if self.isVisible() and not self._update_timer.isActive():
            self._update_timer.start()

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        try:
            target = QRectF(self.contentsRect().adjusted(5, 5, -5, -5))
            if self.scene.page_id is None or target.isEmpty():
                return
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            self.scene.render_drawing_thumbnail(painter, target)
        finally:
            painter.end()


class LibraryPanel(QWidget):
    """右侧停靠的设备库：两个库并排为选项卡，双击设备打开配置。"""

    edit_requested = Signal(int)     # 双击/新建后：打开设备库配置
    open_library_requested = Signal(str)
    library_changed = Signal()       # 设备库内容变化（新增/复制/删除）
    called_devices_synced = Signal()

    def __init__(self, db, scene, parent=None):
        super().__init__(parent)
        self.db = db
        self._devices = []
        self._categories = {}
        self._browse_expanded = None
        self._tools = {}
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 3, 4, 4)
        v.setSpacing(2)
        heading = QWidget()
        heading.setObjectName("deviceLibraryHeading")
        top = QHBoxLayout(heading)
        top.setContentsMargins(5, 0, 2, 0)
        top.setSpacing(2)
        lbl_lib = QLabel(i18n.tr("设备库"))
        lbl_lib.setProperty("sidebarHeading", True)
        top.addWidget(lbl_lib)
        top.addStretch(1)
        for kind, tip, slot in (
                ("sidebar_expand", "展开全部设备分类", lambda: self._expand_library_trees(True)),
                ("sidebar_collapse", "折叠全部设备分类", lambda: self._expand_library_trees(False)),
                ("fit", "显示或隐藏图纸缩略图", self._toggle_thumbnail)):
            button = QToolButton()
            button.setAutoRaise(True)
            button.setIconSize(QSize(16, 16))
            button.setFixedSize(23, 23)
            button.setToolTip(i18n.tr(tip))
            button.setAccessibleName(i18n.tr(tip))
            button.clicked.connect(slot)
            self._tools[kind] = button
            top.addWidget(button)
        self._tools["fit"].setCheckable(True)
        self.refresh_icons()
        v.addWidget(heading)
        self.search = QLineEdit()
        self.search.setProperty("compactSidebar", True)
        self.search.setPlaceholderText(i18n.tr("搜索名称、型号或类型"))
        self.search.setClearButtonEnabled(True)
        self.category_filter = QComboBox()
        self.category_filter.setProperty("compactSidebar", True)
        self.category_filter.setAccessibleName(i18n.tr("设备类型筛选"))
        self.category_filter.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.category_filter.setMinimumContentsLength(5)
        self.usage_filter = make_device_usage_filter()
        self.usage_filter.setProperty("compactSidebar", True)
        self._filtered_used_device_ids = set()
        self.tabs = QTabWidget()
        self.tabs.setObjectName("deviceLibrarySidebar")
        self.tabs.setProperty("compactSidebar", True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.tabBar().setExpanding(True)
        self.tabs.tabBar().setUsesScrollButtons(False)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideRight)
        self.trees = {}
        for scope in ("global", "project", "called"):
            tree = BranchTree()
            tree.setHeaderHidden(True)
            tree.use_sidebar_style(compact_device_leaves=True)
            tree.setIndentation(SIDEBAR_INDENT)
            tree.setUniformRowHeights(True)
            # 支持按住 Ctrl / Shift 多选，便于一次删除多个设备
            tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            tree.itemDoubleClicked.connect(self._double_click)
            # 设备树右键菜单：快速新增/编辑/复制/删除设备
            tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            tree.customContextMenuRequested.connect(
                lambda pos, t=tree, s=scope: self._tree_menu(pos, t, s))
            self.trees[scope] = tree
        self.labels = {"global": "通用设备库", "project": "项目设备库"}
        self.scope_pages, self.called_panel = make_device_library_pages(
            self.trees, self._sync_called_devices, "ui/library_project_called_split")
        for scope, page in self.scope_pages.items():
            self.tabs.addTab(page, i18n.tr(self.labels[scope]))
        self.thumbnail = _DrawingThumbnail(scene, self)
        self.preview_split = QSplitter(Qt.Orientation.Vertical, self)
        self.preview_split.setProperty("schematicGrip", True)
        self.preview_split.setChildrenCollapsible(False)
        self.preview_split.setHandleWidth(7)
        self.preview_split.addWidget(self.tabs)
        self.preview_split.addWidget(self.thumbnail)
        self.preview_split.setSizes([330, 220])
        remember_splitter(self.preview_split, "ui/library_preview_split")
        filters = QHBoxLayout()
        filters.setSpacing(4)
        filters.addWidget(self.search, 1)
        filters.addWidget(self.category_filter)
        v.addLayout(filters)
        v.addWidget(self.usage_filter)
        v.addWidget(self.preview_split, 1)
        self.restore_view_settings()

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)
        self._filter_timer.timeout.connect(self._apply_filters)
        self.search.textChanged.connect(lambda *_: self._filter_timer.start())
        self.category_filter.currentIndexChanged.connect(self._apply_filters)
        self.usage_filter.currentIndexChanged.connect(self._apply_filters)
        self.tabs.currentChanged.connect(self._on_scope_changed)
        self.refresh()

    def refresh_icons(self):
        if hasattr(self, "called_panel"):
            self.called_panel.refresh_icon()
        for kind, button in self._tools.items():
            button.setIcon(drawing_icons.tool_icon(kind))
        self._refresh_category_icons()

    def _refresh_category_icons(self):
        for tree in getattr(self, "trees", {}).values():
            category_icons.refresh_tree(tree)
        if hasattr(self, "category_filter"):
            category_icons.refresh_combo(self.category_filter)

    def restore_view_settings(self):
        shown = QSettings().value(THUMBNAIL_VISIBLE_KEY, True, type=bool)
        self._set_thumbnail_visible(shown)

    def _toggle_thumbnail(self, shown):
        QSettings().setValue(THUMBNAIL_VISIBLE_KEY, shown)
        self._set_thumbnail_visible(shown)

    def _set_thumbnail_visible(self, shown):
        self._tools["fit"].setChecked(shown)
        self.thumbnail.setVisible(shown)
        if shown:
            self.thumbnail.update()

    def set_db(self, db):
        self.db = db
        self._browse_expanded = None
        self.refresh()

    def _expand_library_trees(self, expand):
        scopes = ("global",) if self.tabs.currentWidget() is self.scope_pages["global"] else ("project", "called")
        for scope in scopes:
            tree = self.trees[scope]
            (tree.expandAll if expand else tree.collapseAll)()

    def _sync_called_devices(self):
        if confirm_called_device_sync(self, self.db):
            self.called_devices_synced.emit()

    def refresh(self):
        self._devices = self.db.list_devices(summary=True)
        self._synced_conflicts = self.db.synced_conflict_ids()
        self._called_ids = self.db.called_device_ids()
        self._catalog = device_type_catalog(self.db)
        self._categories = {key: label for key, (label, _paths) in self._catalog.items()}
        self._on_scope_changed()

    def refresh_project_usage(self):
        if (self.usage_filter.currentData() is not None
                and self.db.used_project_device_ids() != self._filtered_used_device_ids):
            self._apply_filters()

    def _on_scope_changed(self, *_):
        category = self.category_filter.currentData()
        categories = self._categories
        if self.tabs.currentWidget() is self.scope_pages["project"]:
            project_types = {device["category"] for device in self._devices
                             if device.get("scope", "project") == "project"}
            categories = {key: label for key, label in categories.items() if key in project_types}
        with QSignalBlocker(self.category_filter):
            self.category_filter.clear()
            self.category_filter.addItem(i18n.tr("全部类型"), "")
            for key, label in categories.items():
                category_icons.add_combo_item(self.category_filter, key, label)
            self.category_filter.setCurrentIndex(max(0, self.category_filter.findData(category)))
        self._apply_filters()

    @staticmethod
    def _category_items(tree):
        for item in iter_tree_items(tree):
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(data, dict) and data.get("type") == "category":
                yield item, (data["category"], data.get("subcategory", ""))

    def _apply_filters(self, *_):
        self._filter_timer.stop()
        keywords = self.search.text().casefold().split()
        category = self.category_filter.currentData()
        usage = self.usage_filter.currentData()
        filter_usage = usage is not None
        self._filtered_used_device_ids = self.db.used_project_device_ids() if filter_usage else set()
        filtering = bool(keywords or category or filter_usage)
        expanded = {scope: {key for item, key in self._category_items(tree) if item.isExpanded()}
                    for scope, tree in self.trees.items()}
        if self._browse_expanded is None and filtering:
            self._browse_expanded = expanded
        elif self._browse_expanded is not None and not filtering:
            expanded, self._browse_expanded = self._browse_expanded, None
        devices = []
        catalog = {key: entry for key, entry in self._catalog.items()
                   if not keywords and (not category or category == key)}
        for device in self._devices:
            if filter_usage and (device["id"] in self._filtered_used_device_ids) != usage:
                continue
            key = device["category"]
            if category and category != key:
                continue
            if not keywords:
                devices.append(device)
                continue
            label = self._categories.get(key, key)
            haystack = " ".join(str(value or "") for value in (
                device["name"], device["part_number"], device["subcategory"],
                label, category_presentation.label(key, label),
                category_presentation.display_path(key, device["subcategory"]))).casefold()
            if all(word in haystack for word in keywords):
                devices.append(device)
        for scope, tree in self.trees.items():
            scoped = [d for d in devices if ("called" if d["id"] in self._called_ids
                       else d.get("scope", "project")) == scope]
            current = tree.currentItem()
            cur = current.data(0, Qt.ItemDataRole.UserRole) if current is not None else None
            fill_device_tree(tree, scoped, cur, scope=scope,
                             expand=bool(keywords), catalog=None if scope == "called" else catalog,
                             hide_empty=filter_usage)
            if scope == "global":
                mark_synced_conflicts(tree, self._synced_conflicts)
            if not keywords:
                for item, key in self._category_items(tree):
                    item.setExpanded(key in expanded[scope])
            if filtering and not scoped and (filter_usage or scope == "project" or not catalog):
                empty = QTreeWidgetItem([i18n.tr("没有匹配的设备")])
                empty.setFlags(Qt.ItemFlag.NoItemFlags)
                tree.addTopLevelItem(empty)
            # 页签显示“库名（设备数）”：模板走 trf，切换语言后重建即可双语来回
            if scope == "called":
                self.called_panel.set_sync_available(bool(self._called_ids))
                continue
            self.tabs.setTabText(
                self.tabs.indexOf(self.scope_pages[scope]),
                i18n.trf("{label}（{n}）", label=i18n.tr(self.labels[scope]),
                         n=len(scoped)))

    def _double_click(self, item, col=0):
        did = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        if isinstance(did, int):
            self.edit_requested.emit(did)

    def _tree_menu(self, pos, tree, scope):
        called_tree = scope == "called"
        if called_tree:
            scope = "project"
        item = tree.itemAt(pos)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        # 右键点在已多选的设备上时，按整个多选批量处理；否则只处理右键的那一台
        selected = [it.data(0, Qt.ItemDataRole.UserRole) for it in tree.selectedItems()]
        selected = [i for i in selected if isinstance(i, int)]
        targets = selected if isinstance(data, int) and data in selected else (
            [data] if isinstance(data, int) else [])
        menu = QMenu(self)
        act_open_library = menu.addAction(i18n.tr("打开设备库管理…"))
        act_edit = None
        if called_tree and isinstance(data, int):
            edit_target = self.db.called_device_library_target(data)
            act_edit = menu.addAction(i18n.tr("修改零部件…"))
            act_edit.setEnabled(edit_target is not None)
        act_copy = act_del = act_copy_lib = None
        act_manage_types = None
        is_category = isinstance(data, dict) and data.get("type") == "category"
        if data is None or is_category:
            act_manage_types = menu.addAction(i18n.tr("类型管理…"))
        menu.addSeparator()
        lib_label = "通用设备库" if scope == "global" else "项目设备库"
        other_scope = "project" if scope == "global" else "global"
        other_label = "项目设备库" if other_scope == "project" else "通用设备库"
        if isinstance(data, int):
            # 具体设备节点
            act_copy = menu.addAction(i18n.tr("复制设备…"))
            ready = bool(self.db.library_ready(other_scope))
            text = i18n.trf("复制到{lib}", lib=i18n.tr(other_label))
            if not ready:
                text = i18n.trf("复制到{lib}（目标库不可用）", lib=i18n.tr(other_label))
            act_copy_lib = menu.addAction(text)
            called = self.db.called_device_ids() if other_scope == "global" else set()
            requires_sync = bool(called.intersection(targets))
            act_copy_lib.setEnabled(ready and not requires_sync)
            if requires_sync:
                act_copy_lib.setToolTip(i18n.tr("请在「通用库调用零部件」中使用同步按钮。"))
            if not ready:
                act_copy_lib.setToolTip(i18n.tr("目标设备库不存在、未初始化或只读。"))
            act_del = menu.addAction(
                i18n.trf("删除所选设备（{n} 个）", n=len(targets))
                if len(targets) > 1 else i18n.tr("删除设备"))
            act_del.setEnabled(not called_tree)
            menu.addSeparator()
        act_new = menu.addAction(i18n.tr("新建零部件") if is_category else
                                 i18n.trf("{lib}：新增设备…", lib=i18n.tr(lib_label)))
        act_new.setEnabled(not called_tree)
        act_eplan = None
        type_actions = {}
        if is_category and not called_tree:
            act_eplan = menu.addAction(i18n.tr("导入 EPLAN 设备…"))
            category = data["category"]
            path = data.get("subcategory") or ""
            fixed = category_presentation.fixed_category(category, path)
            type_actions = {
                menu.addAction(i18n.tr("新建子类型")): lambda: _prompt_new_subcategory(
                    self, self.db, category, path, scope=scope) is not None,
                menu.addAction(i18n.tr("复制")): lambda: bool(
                    self.db.copy_subcategory(category, path, scope) if path else
                    self.db.copy_category(category, scope)),
            }
            delete = menu.addAction(i18n.tr("删除"))
            rename = menu.addAction(i18n.tr("重命名"))
            delete.setEnabled(not category_presentation.category_deletion_protected(category, path))
            rename.setEnabled(not fixed)
            type_actions[delete] = lambda: _delete_category(self, self.db, category, path)
            type_actions[rename] = lambda: _rename_category(self, self.db, category, path) is not None
        # 设备库树含“设备 → 插头 → 引脚”层级：右键一键展开/折叠整棵列表
        menu.addSeparator()
        menu.addAction(i18n.tr("一键展开"), tree.expandAll)
        menu.addAction(i18n.tr("一键折叠"), tree.collapseAll)
        chosen = menu.exec(tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_edit:
            self.edit_requested.emit(edit_target)
        elif chosen is act_open_library:
            if isinstance(data, int):
                self.edit_requested.emit(data)
            else:
                self.open_library_requested.emit(scope)
        elif chosen is act_manage_types:
            manager = CategoryManagerDialog(self.db, self)
            if is_category:
                manager.select_type(data["category"], data.get("subcategory") or None)
            manager.exec()
            if manager.modified:
                self.refresh()
                self.library_changed.emit()
        elif chosen is act_eplan:
            from .eplan_dialog import import_eplan
            first = import_eplan(self, scope, category, path)
            if first is not None:
                self.refresh()
                self.library_changed.emit()
                self._select_device(scope, first)
        elif chosen is act_new:
            dlg = NewDeviceDialog(
                self.db, self, category=data["category"] if is_category else "other",
                subcategory=data["subcategory"] if is_category else "", scope=scope)
            dlg.types_changed.connect(self.library_changed.emit)
            if dlg.exec() != QDialog.DialogCode.Accepted or dlg.created_device_id is None:
                return
            self.refresh()
            self.library_changed.emit()
            self.edit_requested.emit(dlg.created_device_id)
        elif chosen is act_copy:
            new_id = self._copy_device(data, scope)
            if new_id is None:
                return
            self.refresh()
            self.library_changed.emit()
            self.edit_requested.emit(new_id)
        elif chosen is act_copy_lib:
            self._copy_to_library(scope, other_scope, targets)
        elif chosen is act_del:
            self._delete_devices(targets)
        elif chosen in type_actions:
            try:
                changed = type_actions[chosen]()
            except (ValueError, sqlite3.DatabaseError) as exc:
                QMessageBox.warning(self, chosen.text(), str(exc))
                return
            if changed:
                self.refresh()
                self.library_changed.emit()

    def _copy_device(self, device_id, scope):
        """复制设备：先弹出输入框让用户手动填写新名称，返回新设备 id。"""
        full = self.db.get_device_full(device_id)
        if full is None:
            return None
        default = self.db.unique_copy_name(full["name"], scope)
        text, ok = QInputDialog.getText(
            self, i18n.tr("复制设备"), i18n.tr("请输入新设备名称："), text=default)
        if not ok:
            return None
        name = str(text or "").strip()
        if not name:
            QMessageBox.warning(self, i18n.tr("复制设备"), i18n.tr("名称不能为空。"))
            return None
        if self.db.device_name_in_scope(name, scope) is not None:
            QMessageBox.warning(
                self, i18n.tr("名称重复"),
                i18n.trf("名称“{name}”已存在，请换一个名称。", name=name))
            return None
        return self.db.copy_device(device_id, name=name)

    def _delete_device(self, device_id):
        """右键直接删除单台设备（无需先打开设备库管理对话框）。"""
        self._delete_devices([device_id])

    def _delete_devices(self, device_ids):
        """批量删除设备：一次确认，逐台清理插头/引脚/附件。"""
        ids = [d for d in (device_ids or []) if isinstance(d, int)]
        if not ids:
            return
        try:
            self.db.check_devices_deletable(ids)
        except (ValueError, sqlite3.DatabaseError) as exc:
            QMessageBox.warning(self, i18n.tr("删除设备"), str(exc))
            return
        tip = (i18n.trf("确定要删除所选 {n} 个设备吗？此操作不可恢复。", n=len(ids))
               if len(ids) > 1 else i18n.tr("确定要删除该设备吗？此操作不可恢复。"))
        reply = QMessageBox.question(self, i18n.tr("删除设备"), tip,
                                     QMessageBox.StandardButton.Yes |
                                     QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self.db.delete_devices(ids)
        except (ValueError, sqlite3.DatabaseError) as exc:
            QMessageBox.warning(self, i18n.tr("删除设备"), str(exc))
            return
        self.refresh()
        self.library_changed.emit()

    # ---------- 跨库复制（通用 ↔ 项目） ----------
    def _ask_copy_conflict(self, name):
        """返回 (choice, all_flag)；choice ∈ {'rename','skip'}。"""
        dlg = _CopyConflictDialog(name, self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.choice() == "rename":
            return "rename", dlg.all_checked()
        return "skip", dlg.all_checked()

    def _select_device(self, scope, device_id):
        tree = self.trees.get(scope)
        if tree is None:
            return
        for item in iter_tree_items(tree):
            if item.data(0, Qt.ItemDataRole.UserRole) == device_id:
                parent = item.parent()
                while parent is not None:
                    parent.setExpanded(True)
                    parent = parent.parent()
                tree.setCurrentItem(item)
                tree.scrollToItem(item)
                return

    def _copy_to_library(self, source_scope, target_scope, device_ids):
        """把所选设备复制到另一设备库；只在遇到同名时询问。返回统计字典。"""
        ids = [d for d in (device_ids or []) if isinstance(d, int)]
        stats = {"ok": 0, "copies": 0, "skipped": 0, "failed": 0,
                 "asked": 0, "errors": [], "new_ids": []}
        if not ids:
            return stats
        target_label = i18n.tr(self.labels.get(target_scope, "设备库"))
        if not self.db.library_ready(target_scope):
            QMessageBox.warning(
                self, i18n.tr("复制设备"),
                i18n.trf("目标库“{lib}”不存在、未初始化或只读，无法复制。",
                         lib=target_label))
            return stats
        remembered = None
        for did in ids:
            full = self.db.get_device_full(did)
            if full is None:
                stats["failed"] += 1
                stats["errors"].append(i18n.tr("源设备不存在，可能已被删除。"))
                continue
            base = (full.get("name") or "").strip()
            is_copy = False
            new_name = base
            if self.db.device_name_in_scope(base, target_scope) is not None:
                if remembered is None:
                    choice, all_flag = self._ask_copy_conflict(base)
                    stats["asked"] += 1
                    if all_flag:
                        remembered = choice
                else:
                    choice = remembered
                if choice != "rename":
                    stats["skipped"] += 1
                    continue
                new_name = self.db.unique_copy_name(base, target_scope)
                is_copy = True
            try:
                new_id = self.db.copy_device_to_library(did, target_scope,
                                                        name=new_name)
            except Exception as exc:
                stats["failed"] += 1
                stats["errors"].append(str(exc) or i18n.tr("复制失败。"))
                continue
            stats["ok"] += 1
            stats["copies"] += 1 if is_copy else 0
            stats["new_ids"].append(new_id)
        # 刷新并选中目标库的新项
        if stats["new_ids"]:
            with QSignalBlocker(self.tabs):
                self.tabs.setCurrentWidget(self.scope_pages[target_scope])
        self.refresh()
        if stats["new_ids"]:
            self._select_device(target_scope, stats["new_ids"][-1])
            self.thumbnail.update()
            self.library_changed.emit()
        # 无重名且全成功：不弹任何对话框
        if stats["asked"] or stats["failed"]:
            msg = i18n.trf("成功 {ok}（含副本 {cp}）、跳过 {sk}",
                           ok=stats["ok"], cp=stats["copies"], sk=stats["skipped"])
            if stats["failed"]:
                msg += i18n.trf("、失败 {n}", n=stats["failed"])
                msg += "\n" + "\n".join(stats["errors"][:5])
            QMessageBox.information(self, i18n.trf("复制到{lib}", lib=target_label), msg)
        return stats
