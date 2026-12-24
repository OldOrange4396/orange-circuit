"""图库窗口：文件管理器式浏览本地 `图库/` 文件夹，也可作为「从图库导入」选择器。"""
import os
import time
from .project_filenames import project_filename, project_import_location

from PySide6.QtCore import QItemSelectionModel, QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton,
                               QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout,
                               QWidget)

from . import i18n, theme
from .layout_state import remember_header, remember_splitter
from .import_progress import ExportProgress, ImportProgress, run_import
from .export_target import check_export_target, export_error_message
from .gallery import (TYPE_DIRS, TYPE_LABELS, TYPE_ORDER, GalleryLibrary, gallery, is_protected_folder,
                      human_size, human_time, thumbnail_bytes, type_of_name)

_DETACHED_WORKERS = set()


def _detach_worker(worker):
    """窗口关闭时缩略图线程还没结束：脱离父对象并保留引用，线程结束后再释放。"""
    worker.setParent(None)
    _DETACHED_WORKERS.add(worker)

    def _done(w=worker):
        _DETACHED_WORKERS.discard(w)
        w.deleteLater()

    worker.finished.connect(_done)


class _ThumbWorker(QThread):
    """后台生成缩略图，避免打开图库时卡住界面。"""

    ready = Signal(str, object)

    def __init__(self, items, parent=None):
        super().__init__(parent)
        self._items = [dict(it) for it in items]
        self._stop = False
        self._dark = theme.is_dark(theme.current())

    def stop(self):
        self._stop = True

    def run(self):
        for it in self._items:
            if self._stop:
                return
            try:
                data = thumbnail_bytes(it, 160, 100, dark=self._dark)
            except Exception:
                data = None
            self.ready.emit(it.get("id") or "", data)


def _pixmap_from_bytes(data, w=96, h=60):
    if not data:
        return QPixmap()
    pm = QPixmap()
    if not pm.loadFromData(data):
        return QPixmap()
    return pm.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatio,
                     Qt.TransformationMode.SmoothTransformation)


class GalleryDialog(QDialog):
    """本地图库窗口。

    pick_mode=True 时作为选择器使用：接受后通过 selected_items() 拿到真实文件路径，
    调用方可以直接走原有导入链路（不是另一套渲染逻辑）。
    """

    COLUMNS = ("缩略图", "名称", "类型", "大小", "来源", "导入时间")

    def __init__(self, parent=None, pick_mode=False, multi=True, types=None,
                 title=None, *, filter_types=False):
        super().__init__(parent)
        self.lib = gallery()
        self.pick_mode = bool(pick_mode)
        self.multi = bool(multi)
        self.visible_types = tuple(key for key in TYPE_ORDER if key in types) if filter_types and types else TYPE_ORDER
        self._rows = []
        self._thumb_worker = None
        self._old_workers = []
        self.setWindowTitle(title or ("从图库导入" if pick_mode else "图库"))
        self.resize(1120, 720)
        self.setAcceptDrops(True)
        if not pick_mode:
            self.setWindowModality(Qt.WindowModality.NonModal)
        self._build_ui()
        self.refresh()

    # ---------- UI ----------
    def _build_ui(self):
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 10, 10, 10)
        v.setSpacing(8)

        head = QHBoxLayout()
        self.ed_search = QLineEdit()
        self.ed_search.setPlaceholderText("搜索名称 / 来源")
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.textChanged.connect(lambda *_: self._fill_table())
        self.cb_sort = QComboBox()
        self.cb_sort.addItem("按导入时间", "time")
        self.cb_sort.addItem("按名称", "name")
        self.cb_sort.addItem("按大小", "size")
        self.cb_sort.currentIndexChanged.connect(lambda *_: self._fill_table())
        self.b_refresh = QPushButton("刷新图库")
        self.b_refresh.setToolTip("重新扫描图库文件夹：手动放进去或删掉的文件会立即同步")
        self.b_refresh.clicked.connect(self.refresh)
        self.b_folder = QPushButton("打开图库文件夹")
        self.b_folder.setToolTip("用资源管理器打开图库目录，可直接把文件拖进去")
        self.b_folder.clicked.connect(self._open_folder)
        head.addWidget(QLabel("搜索:"))
        head.addWidget(self.ed_search, 1)
        head.addWidget(QLabel("排序:"))
        head.addWidget(self.cb_sort)
        head.addWidget(self.b_refresh)
        head.addWidget(self.b_folder)
        self.b_new_folder = QPushButton("新建文件夹…")
        self.b_new_folder.clicked.connect(self._create_category)
        head.addWidget(self.b_new_folder)
        v.addLayout(head)

        body = QSplitter(Qt.Orientation.Horizontal)
        self.cat_list = QListWidget()
        self.cat_list.setFixedWidth(150)
        self.cat_list.itemClicked.connect(lambda *_: self._fill_table())
        self.cat_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cat_list.customContextMenuRequested.connect(self._folder_menu)
        body.addWidget(self.cat_list)

        right = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setIconSize(QSize(96, 60))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection if self.multi
            else QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        for col, width in ((0, 112), (1, 280), (2, 70), (3, 90), (4, 220), (5, 150)):
            self.table.setColumnWidth(col, width)
        remember_header(self.table.horizontalHeader(), "gallery/file_columns")
        self.table.itemSelectionChanged.connect(self._update_preview)
        self.table.itemDoubleClicked.connect(self._double_click)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._file_menu)
        right.addWidget(self.table)

        preview = QWidget()
        pv = QHBoxLayout(preview)
        pv.setContentsMargins(0, 0, 0, 0)
        self.lbl_thumb = QLabel()
        self.lbl_thumb.setFixedSize(300, 190)
        self.lbl_thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._preview_dark = theme.is_dark(theme.current())
        self._style_preview()
        self.lbl_info = QLabel("")
        self.lbl_info.setWordWrap(True)
        self.lbl_info.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        pv.addWidget(self.lbl_thumb)
        pv.addWidget(self.lbl_info, 1)
        right.addWidget(preview)
        right.setSizes([520, 190])
        remember_splitter(right, "gallery/preview_split")
        body.addWidget(right)
        body.setStretchFactor(0, 0)
        body.setStretchFactor(1, 1)
        v.addWidget(body, 1)

        btns = QHBoxLayout()
        if not self.pick_mode:
            self.b_import = QPushButton("导入文件…")
            self.b_import.setToolTip("从外部批量选择图片 / DXF / STP 等文件")
            self.b_import.clicked.connect(self._import_files)
            self.b_import_dir = QPushButton("导入文件夹…")
            self.b_import_dir.setToolTip("选择一个文件夹，递归导入其中的所有文件")
            self.b_import_dir.clicked.connect(self._import_folder)
            self.b_zip_in = QPushButton("导入图库 ZIP…")
            self.b_zip_in.setToolTip("导入别人分享的图库包，同名同内容会自动合并")
            self.b_zip_in.clicked.connect(self._import_zip)
            self.b_zip_out = QPushButton("导出图库 ZIP…")
            self.b_zip_out.setToolTip("把整个图库（含清单文件）打包发给别人")
            self.b_zip_out.clicked.connect(self._export_zip)
            self.b_online = QPushButton("共享图库（在线）…")
            self.b_online.setToolTip("浏览 / 下载 / 上传共享图库（在线）（与在线设备库共用同一套账号）")
            self.b_online.clicked.connect(self._open_online)
            self.b_upload_online = QPushButton("上传选中图到在线…")
            self.b_upload_online.setToolTip("把本地图库里选中的这张图追加到你在线的图库包")
            self.b_upload_online.clicked.connect(self._upload_selected_online)
            for b in (self.b_import, self.b_import_dir, self.b_zip_in,
                      self.b_zip_out, self.b_online, self.b_upload_online):
                btns.addWidget(b)
        self.b_delete = QPushButton("删除")
        self.b_delete.setToolTip("从图库中删除选中的文件")
        self.b_delete.clicked.connect(self._delete_selected)
        btns.addWidget(self.b_delete)
        btns.addStretch(1)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color:palette(mid);")
        btns.addWidget(self.lbl_status)
        box = QDialogButtonBox()
        if self.pick_mode:
            self.b_ok = box.addButton("使用所选", QDialogButtonBox.ButtonRole.AcceptRole)
            self.b_ok.clicked.connect(self._accept_pick)
        box.addButton("关闭", QDialogButtonBox.ButtonRole.RejectRole)
        box.rejected.connect(self.reject)
        btns.addWidget(box)
        v.addLayout(btns)

    def _open_folder(self):
        try:
            os.startfile(self.lib.root)  # type: ignore[attr-defined]
        except Exception:
            QMessageBox.information(self, "图库", "图库文件夹：\n%s" % self.lib.root)

    # ---------- 数据 ----------
    def _read_library_index(self):
        return self.lib.scan(), {key: self.lib.category_folders(key) for key in TYPE_ORDER}

    def refresh(self, *, index=None):
        items, category_folders = self._read_library_index() if index is None else index
        items = [item for item in items if item["type"] in self.visible_types]
        self._items = items
        counts = {}
        for item in items:
            key = item["type"]
            counts[key] = counts.get(key, 0) + 1
        if hasattr(self, "lbl_status"):
            self.lbl_status.setToolTip("当前图库：%s" % self.lib.root)
        cur = self.cat_list.currentItem()
        cur_key = cur.data(Qt.ItemDataRole.UserRole) if cur else ""
        self.cat_list.blockSignals(True)
        self.cat_list.clear()
        total = sum(counts.values())
        entries = [("", "全部", total)]
        for key in self.visible_types:
            entries.append((key, TYPE_LABELS[key], counts.get(key, 0)))
            folders = dict.fromkeys(category_folders[key], 0)
            for it in items:
                parts = it["rel"].split("/")
                if it["type"] != key or parts[0] != TYPE_DIRS[key]:
                    continue
                for depth in range(1, len(parts) - 1):
                    folder = "/".join(parts[1:depth + 1])
                    folders[folder] = folders.get(folder, 0) + 1
            for folder, count in sorted(folders.items()):
                entries.append((key + "/" + folder, "  " + folder, count))
        for key, label, n in entries:
            item = QListWidgetItem("%s（%d）" % (label, n))
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.cat_list.addItem(item)
            if key == cur_key:
                self.cat_list.setCurrentItem(item)
        if self.cat_list.currentItem() is None:
            self.cat_list.setCurrentRow(0)
        self.cat_list.blockSignals(False)
        self._fill_table()

    def reload_library(self):
        """设置页修改图库目录后，重新绑定并扫描新的图库目录。"""
        self.lib = gallery()
        self.refresh()

    def _current_type(self):
        item = self.cat_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else ""

    def _select_category(self, key):
        for row in range(self.cat_list.count()):
            if self.cat_list.item(row).data(Qt.ItemDataRole.UserRole) == key:
                self.cat_list.setCurrentRow(row)
                self._fill_table()
                break

    def _create_category(self):
        key, _, parent = self._current_type().partition("/")
        if not key and len(self.visible_types) == 1:
            key = self.visible_types[0]
        if not key:
            labels = [i18n.tr(TYPE_LABELS[k]) for k in self.visible_types]
            label, ok = QInputDialog.getItem(
                self, i18n.tr("新建文件夹"), i18n.tr("所属分类"), labels, 0, False)
            if not ok:
                return
            key = self.visible_types[labels.index(label)]
        location = "/".join(filter(None, (i18n.tr(TYPE_LABELS[key]), parent)))
        name, ok = QInputDialog.getText(
            self, i18n.tr("新建文件夹"), i18n.trf("在 {location} 下新建文件夹", location=location))
        name = name.strip()
        if not ok or not name:
            return
        if "/" in name or "\\" in name:
            QMessageBox.warning(self, "新建文件夹", "请输入单个文件夹名称。")
            return
        category = "/".join(filter(None, (parent, name)))
        try:
            self.lib.create_category(key, category)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "新建文件夹失败", str(exc))
            return
        self.refresh()
        self._select_category(key + "/" + category)

    def _file_menu(self, pos):
        row = self.table.rowAt(pos.y())
        if not 0 <= row < len(self._rows):
            return
        item = self._rows[row]
        if row not in {index.row() for index in self.table.selectedIndexes()}:
            self.table.selectRow(row)
        menu = QMenu(self)
        copy_name = menu.addAction(i18n.tr("复制名称"))
        rename = menu.addAction("重命名…")
        move = menu.addAction("移动到文件夹…")
        delete = menu.addAction("删除")
        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == copy_name:
            QApplication.clipboard().setText(os.path.splitext(item["name"])[0])
            return
        if chosen == delete:
            self._delete_selected()
            return
        if chosen == rename:
            name, ok = QInputDialog.getText(
                self, i18n.tr("重命名文件"), i18n.tr("文件名称（保留原扩展名）"),
                text=os.path.splitext(item["name"])[0])
            if not ok:
                return
            try:
                renamed = self.lib.rename_file(item["id"], name)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "重命名失败", str(exc))
                return
            self.refresh()
            self._select_id(renamed["id"])
            return
        if chosen != move:
            return
        key = item["type"]
        folders = ["", *self.lib.category_folders(key)]
        labels = [i18n.tr(TYPE_LABELS[key]) + ("/" + folder if folder else "") for folder in folders]
        label, ok = QInputDialog.getItem(
            self, i18n.tr("移动到文件夹"), i18n.tr("目标文件夹"), labels, 0, False)
        if not ok:
            return
        folder = folders[labels.index(label)]
        try:
            moved = self.lib.move_to_category(item["id"], folder)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "移动文件失败", str(exc))
            return
        self.refresh()
        self._select_category(key + "/" + folder if folder else key)
        self._select_id(moved["id"])

    def _folder_menu(self, pos):
        item = self.cat_list.itemAt(pos)
        if item is None:
            return
        key, _, category = str(item.data(Qt.ItemDataRole.UserRole) or "").partition("/")
        if not category:
            return
        menu = QMenu(self)
        rename = menu.addAction("重命名…")
        rename.setEnabled(not is_protected_folder(category))
        if menu.exec(self.cat_list.viewport().mapToGlobal(pos)) != rename:
            return
        name, ok = QInputDialog.getText(
            self, i18n.tr("重命名文件夹"), i18n.tr("文件夹名称"), text=category.split("/")[-1])
        if not ok:
            return
        try:
            renamed = self.lib.rename_category(key, category, name)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "重命名失败", str(exc))
            return
        self.refresh()
        self._select_category(key + "/" + renamed)

    def _filtered(self):
        key = self._current_type()
        items = self.lib.filter_items(self._items, key, self.ed_search.text().strip())
        order = self.cb_sort.currentData()
        if order == "name":
            items.sort(key=lambda it: it["name"].lower())
        elif order == "size":
            items.sort(key=lambda it: -int(it.get("size") or 0))
        else:
            items.sort(key=lambda it: -(it.get("created") or it.get("mtime") or 0))
        return items

    def _fill_table(self):
        if self._thumb_worker is not None:
            self._thumb_worker.stop()
            self._old_workers.append(self._thumb_worker)
            self._thumb_worker = None
        self._rows = self._filtered()
        self._row_by_id = {item["id"]: row for row, item in enumerate(self._rows)}
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._rows))
        for row, it in enumerate(self._rows):
            thumb_item = QTableWidgetItem()
            thumb_item.setData(Qt.ItemDataRole.UserRole, it["id"])
            self.table.setItem(row, 0, thumb_item)
            name_item = QTableWidgetItem(it["name"])
            name_item.setToolTip(it["path"])
            self.table.setItem(row, 1, name_item)
            self.table.setItem(row, 2, QTableWidgetItem(TYPE_LABELS.get(it["type"], "其他")))
            self.table.setItem(row, 3, QTableWidgetItem(human_size(it["size"])))
            self.table.setItem(row, 4, QTableWidgetItem(it.get("source") or ""))
            self.table.setItem(row, 5, QTableWidgetItem(human_time(it.get("created"))))
            self.table.setRowHeight(row, 64)
        self.lbl_status.setText("共 %d 个" % len(self._rows))
        if self._rows:
            self.table.selectRow(0)
        else:
            self._update_preview()
        # 后台补缩略图
        self._thumb_worker = _ThumbWorker(self._rows, self)
        self._thumb_worker.ready.connect(self._set_thumb)
        self._thumb_worker.finished.connect(self._worker_finished)
        self._thumb_worker.start()

    def _worker_finished(self):
        sender = self.sender()
        if sender in self._old_workers:
            self._old_workers.remove(sender)
        if sender is self._thumb_worker:
            self._thumb_worker = None
        sender.deleteLater()

    def _set_thumb(self, item_id, data):
        if self.sender() is not self._thumb_worker:
            return
        row = self._row_by_id.get(item_id)
        if row is not None:
            cell = self.table.item(row, 0)
            cell.setData(Qt.ItemDataRole.UserRole + 1, True)
            pm = _pixmap_from_bytes(data, 160, 100)
            if not pm.isNull():
                cell.setIcon(QIcon(pm))
        cur = self.selected_items()
        if cur and cur[0]["id"] == item_id:
            self._update_preview()

    def _style_preview(self):
        colors = theme.palette(theme.current())
        self.lbl_thumb.setStyleSheet(
            f"border:1px solid {colors['border']};border-radius:6px;background:{colors['input']};")

    def apply_ui_theme(self, _key):
        self._style_preview()
        dark = theme.is_dark(theme.current())
        if dark == self._preview_dark:
            return
        self._preview_dark = dark
        selected = [item["id"] for item in self.selected_items()]
        self._fill_table()
        self.table.clearSelection()
        selection = self.table.selectionModel()
        for item_id in selected:
            row = self._row_by_id[item_id]
            selection.select(self.table.model().index(row, 1),
                             QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)

    def _update_preview(self, *_):
        items = self.selected_items()
        if not items:
            self.lbl_thumb.clear()
            self.lbl_info.setText("")
            return
        it = items[0]
        cell = self.table.item(self._row_by_id[it["id"]], 0)
        pm = cell.icon().pixmap(160, 100)
        if pm.isNull():
            loaded = cell.data(Qt.ItemDataRole.UserRole + 1)
            self.lbl_thumb.setText("（无预览）" if loaded else "（预览待加载）")
        else:
            self.lbl_thumb.setPixmap(pm.scaled(
                300, 190, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        self.lbl_info.setText(
            "名称：%s\n类型：%s\n大小：%s\n来源：%s\n导入时间：%s\n路径：%s"
            % (it["name"], TYPE_LABELS.get(it["type"], "其他"),
               human_size(it["size"]), it.get("source") or "-",
               human_time(it.get("created")), it["path"]))

    def selected_items(self):
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()})
        return [self._rows[r] for r in rows if 0 <= r < len(self._rows)]

    def _double_click(self, item):
        if self.pick_mode:
            self._accept_pick()
            return
        entry = self._rows[item.row()]
        if entry["type"] == "dxf":
            from .manual_dxf import edit_drawing
            if edit_drawing(self, path=entry["path"]):
                self.refresh()
                self._select_id(entry["id"])

    def _accept_pick(self):
        if not self.selected_items():
            QMessageBox.information(self, self.windowTitle(), "请先选择要使用的图。")
            return
        self.accept()

    # ---------- 导入 / 导出 ----------
    def _import_files(self):
        exts = ("图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.svg *.tif *.tiff *.ico);;"
                "DXF (*.dxf);;STP (*.stp *.step);;所有文件 (*.*)")
        db = getattr(self.parent(), "db", None)
        paths, _ = QFileDialog.getOpenFileNames(
            self, i18n.tr("导入到图库"), project_import_location(db), i18n.tr(exts))
        if not paths:
            return
        self._add_paths(paths, "图库 · 批量导入")

    def _import_folder(self):
        folder = QFileDialog.getExistingDirectory(self, i18n.tr("选择要递归导入的文件夹"))
        if not folder:
            return
        def collect():
            return [os.path.join(base, fn)
                    for base, _dirs, files in os.walk(folder) for fn in files
                    if not fn.startswith(".") and not fn.lower().endswith((".tmp", ".part"))]

        paths = run_import(self, "导入到图库", "正在扫描文件夹…", collect)
        if not paths:
            QMessageBox.information(self, "导入文件夹", "该文件夹里没有可导入的文件。")
            return
        self._add_paths(paths, "图库 · 文件夹导入", folder)

    def _add_paths(self, paths, source, import_root=None):
        lib = self.lib
        with ImportProgress(self, "导入到图库") as progress:
            added, dup, failed, first_id = progress.run(
                "正在准备导入…",
                lambda report: self._copy_paths(lib, paths, source, import_root, report),
                report=True)
            index = progress.run("正在刷新图库列表…", self._read_library_index)
            self.refresh(index=index)
            if first_id:
                self._select_id(first_id)
        msg = "新增 %d 个" % added
        if dup:
            msg += "，%d 个相同内容已存在（未重复保存）" % dup
        if failed:
            msg += "，%d 个读取失败" % failed
        QMessageBox.information(self, "导入到图库", msg)

    @staticmethod
    def _copy_paths(lib, paths, source, import_root, report):
        added = dup = failed = 0
        first_id = ""
        for index, path in enumerate(paths):
            report(index * 100 // len(paths), "正在导入：%s" % os.path.basename(path))
            try:
                category = ()
                if import_root:
                    parts = os.path.relpath(path, import_root).split(os.sep)[:-1]
                    if parts and parts[0].casefold() in {d.casefold() for d in TYPE_DIRS.values()}:
                        parts = parts[1:]
                    category = parts
                item, is_dup = lib.add_file(path, source=source, category=category)
            except Exception:
                failed += 1
                continue
            if is_dup:
                dup += 1
            else:
                added += 1
                first_id = first_id or item.get("id", "")
        if paths:
            report(100, "导入完成")
        return added, dup, failed, first_id

    def _select_id(self, item_id):
        for row, it in enumerate(self._rows):
            if it.get("id") == item_id:
                self.table.selectRow(row)
                self.table.scrollToItem(self.table.item(row, 1))
                return

    def _export_zip(self):
        default = project_filename(getattr(self.parent(), "db", None), time.strftime("图库_%Y%m%d.zip"))
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("导出图库 ZIP"), default, i18n.tr("图库包 (*.zip);;所有文件 (*)"))
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"
        try:
            check_export_target(path, replace=True)
            with ExportProgress(self, "导出图库 ZIP") as progress:
                progress.stage(2, "正在扫描图库…")
                n = progress.run_stage(lambda report: self.lib.export_zip(path, report=report))
        except Exception as exc:
            QMessageBox.warning(self, "导出图库", export_error_message(exc, path))
            return
        QMessageBox.information(
            self, "导出图库",
            "已导出 %d 个图到：\n%s\n\nZIP 内含 manifest.json 清单和原图文件，"
            "可直接发给别人或在另一台电脑导入。" % (n, path))

    def _import_zip(self):
        db = getattr(self.parent(), "db", None)
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr("导入图库 ZIP"), project_import_location(db, time.strftime("图库_%Y%m%d.zip")),
            i18n.tr("图库包 (*.zip);;所有文件 (*)"))
        if not path:
            return
        try:
            lib = self.lib
            with ImportProgress(self, "导入图库") as progress:
                stats = progress.run("正在读取图库压缩包…",
                                     lambda report: lib.import_zip(path, source="图库 · ZIP 导入",
                                                                   progress=report),
                                     report=True)
                index = progress.run("正在刷新图库列表…", self._read_library_index)
                self.refresh(index=index)
        except Exception as exc:
            QMessageBox.warning(self, "导入图库", "导入失败：%s" % exc)
            return
        QMessageBox.information(
            self, "导入图库",
            "新增 %d 个，相同内容合并 %d 个，失败 %d 个。"
            % (stats["added"], stats["duplicated"], stats["failed"]))

    def _delete_selected(self):
        items = self.selected_items()
        if not items:
            return
        reply = QMessageBox.question(
            self, "删除图库文件",
            "确定删除所选 %d 个图吗？\n这会同时从图库文件夹里删除原文件，不可恢复。"
            % len(items),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        for it in items:
            self.lib.remove(it)
        self.refresh()

    def _open_online(self, upload_paths=None):
        try:
            from .gallery_online import OnlineGalleryDialog
        except Exception as exc:
            QMessageBox.warning(self, "共享图库（在线）", "无法打开共享图库（在线）：%s" % exc)
            return
        dlg = OnlineGalleryDialog(self, local_lib=self.lib,
                                  upload_paths=upload_paths)
        dlg.changed.connect(self.refresh)
        self._online_dialog = dlg
        dlg.show()

    def _upload_selected_online(self):
        """本地图库一侧的上传入口：选中的图带路径直接推到在线图库包。"""
        items = self.selected_items()
        if not items:
            QMessageBox.information(self, "上传到在线", "请先在本地图库选中一张图。")
            return
        self._open_online(upload_paths=[items[0]["path"]])

    # ---------- 拖拽 ----------
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = []
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if not path:
                continue
            if os.path.isdir(path):
                for base, _dirs, files in os.walk(path):
                    for fn in files:
                        if fn.startswith(".") or fn.lower().endswith((".tmp", ".part")):
                            continue
                        paths.append(os.path.join(base, fn))
            elif os.path.isfile(path):
                paths.append(path)
        if paths:
            self._add_paths(paths, "图库 · 拖入导入")
            event.acceptProposedAction()

    def closeEvent(self, event):
        for worker in [self._thumb_worker] + list(self._old_workers):
            if worker is not None:
                worker.stop()
                if not worker.wait(1500):
                    _detach_worker(worker)
        self._thumb_worker = None
        self._old_workers = []
        super().closeEvent(event)


def pick_gallery_files(parent=None, multi=True, types=None, title=None, *, filter_types=False):
    """弹出图库选择器，返回所选图的真实路径列表；取消返回 []。

    默认显示图库全部条目；filter_types=True 时仅浏览 types 指定的分类。
    """
    dlg = GalleryDialog(parent, pick_mode=True, multi=multi, types=types, title=title,
                        filter_types=filter_types)
    if dlg.exec() != QDialog.DialogCode.Accepted:
        return []
    return [it["path"] for it in dlg.selected_items()]
