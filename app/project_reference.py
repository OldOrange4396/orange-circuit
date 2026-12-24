"""原生工程参考。独立只读场景，只向编辑窗口传递复制内容。"""
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QTransform
from PySide6.QtWidgets import (QApplication, QDialog, QGraphicsItem, QLineEdit, QMainWindow,
                               QMenu, QMessageBox, QRubberBand, QSplitter, QStackedWidget,
                               QVBoxLayout)
from .canvas import (DeviceItem, SchematicScene, SchematicView, ShapeItem,
                     TextNoteItem, WireAnnotItem, WireItem)
from .db import Database
from .main_window import CoverPage, MainWindow, PageTree


class ReferenceView(SchematicView):
    """不向图元派发编辑事件，保留滚轮、平移和 CAD 框选。"""

    def __init__(self, window):
        super().__init__(window.scene)
        self.owner = window
        self.setInteractive(False)
        self.setTransformationAnchor(self.ViewportAnchor.NoAnchor)
        self.setAcceptDrops(False)
        self.start = None
        self.band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())

    def wheelEvent(self, event):
        # 非交互视图不能依赖 Qt 上次记录的鼠标位置，直接使用本次滚轮坐标。
        event.accept()
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if not delta:
            return
        current = self.transform().m11()
        scale = max(self.ZOOM_MIN, min(self.ZOOM_MAX, current * (1.15 if delta > 0 else 1/1.15)))
        if scale == current:
            return
        pos = event.position()
        anchor = self.viewportTransform().inverted()[0].map(pos)
        # 缩小到图框小于视口时也留出平移空间，防止自动居中改变锚点。
        w, h = self.width()/scale, self.height()/scale
        margin = QRectF(anchor.x()-2*w, anchor.y()-2*h, 4*w, 4*h)
        self.setSceneRect(self.scene().sceneRect().united(margin))
        self.setTransform(QTransform(scale, 0, 0, scale,
                                     pos.x()-anchor.x()*scale, pos.y()-anchor.y()*scale))
        self.horizontalScrollBar().setValue(0)
        self.verticalScrollBar().setValue(0)

    def target(self, pos):
        for item in self.items(pos):
            if isinstance(item, WireAnnotItem):
                return item.owner
            if isinstance(item, (WireItem, ShapeItem, TextNoteItem, DeviceItem)):
                return item

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        self.start = event.position().toPoint()
        event.accept()

    def mouseMoveEvent(self, event):
        if self.start is None:
            return super().mouseMoveEvent(event)
        pos = event.position().toPoint()
        if (pos-self.start).manhattanLength() >= QApplication.startDragDistance():
            self.band.setGeometry(QRect(self.start, pos).normalized())
            self.band.show()
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or self.start is None:
            return super().mouseReleaseEvent(event)
        start, self.start = self.start, None
        pos = event.position().toPoint()
        scene = self.scene()
        add = bool(event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier))
        self.band.hide()
        if (pos-start).manhattanLength() >= QApplication.startDragDistance():
            rect = self.mapToScene(QRect(start, pos).normalized()).boundingRect()
            previous = scene.selectedItems() if add else []
            scene._apply_rubberband_selection(rect, pos.x() < start.x(), add)
            for item in previous:
                item.setSelected(True)
        else:
            item = self.target(pos)
            if not add:
                scene.clearSelection()
            if item:
                item.setSelected(not item.isSelected())
        event.accept()

    def mouseDoubleClickEvent(self, event):
        item = self.target(event.position().toPoint())
        if isinstance(item, WireItem):
            self.owner.select_net(item)
        elif isinstance(item, DeviceItem):
            self.owner.describe(item)
        event.accept()

    def _item_menu(self, vp_pos):
        item = self.target(vp_pos)
        if item and not item.isSelected():
            self.scene().clearSelection()
            item.setSelected(True)
        menu = QMenu(self)
        if isinstance(item, WireItem):
            menu.addAction("选中本页相连导线", lambda: self.owner.select_net(item))
        if isinstance(item, DeviceItem):
            menu.addAction("查看元件信息", lambda: self.owner.describe(item))
        menu.addAction("复制", self.owner.copy_selection)
        menu.addAction("适应图框", self.owner.action_fit)
        menu.exec(self.viewport().mapToGlobal(vp_pos))
        return True


class ProjectReferenceWindow(QMainWindow):
    # 与编辑窗口共用解析、导航及导出，不继承编辑动作和保存生命周期。
    _resolve_part = MainWindow._resolve_part
    _cover_fields = MainWindow._cover_fields
    _refresh_cover = MainWindow._refresh_cover
    _refresh_cross_ref_tree = MainWindow._refresh_cross_ref_tree
    _selected_wires = MainWindow._selected_wires
    def action_fit(self):
        self.view.resetTransform()
        self.view.setSceneRect(QRectF())
        MainWindow.action_fit(self)

    _project_mode = MainWindow._project_mode
    _project_file_stem = MainWindow._project_file_stem
    action_export_pdf = MainWindow.action_export_pdf
    action_export_dxf = MainWindow.action_export_dxf
    _export_schematic_pdf_to = MainWindow._export_schematic_pdf_to
    _pdf_folder_path = MainWindow._pdf_folder_path
    _pdf_nav_info = MainWindow._pdf_nav_info
    _build_pdf_navigation = MainWindow._build_pdf_navigation
    _draw_pdf_part_index = MainWindow._draw_pdf_part_index
    _apply_page_find_highlight = MainWindow._apply_page_find_highlight
    _find_win = _archive_view = None

    def __init__(self, path, editor):
        super().__init__(editor, Qt.Window)
        self.editor = editor
        self.db = Database.open_reference(path)
        self.destroyed.connect(self.db.conn.close)
        self.setWindowTitle(f"{Path(path).name}  ·  工程参考（只读）")
        self.resize(1150, 760)
        self.part_cache = {}
        self._find_highlight = {}
        self.current_page_id = None
        self._recent_pages = OrderedDict()
        self._pin_symbols = {}
        self.scene = self._new_scene()
        self.view = ReferenceView(self)
        self.page_tree = PageTree(self.db)
        self.page_tree.setContextMenuPolicy(Qt.NoContextMenu)
        self.page_tree.setDragEnabled(False)
        self.page_tree.setAcceptDrops(False)
        self.stack = QStackedWidget()
        self.cover_page = CoverPage()
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.cover_page)
        split = QSplitter()
        split.addWidget(self.page_tree)
        split.addWidget(self.stack)
        split.setSizes([250, 900])
        self.setCentralWidget(split)
        self.page_tree.page_selected.connect(self._switch_page)
        self.page_tree.cover_selected.connect(self.show_cover)
        self.page_tree.cross_ref_jump.connect(lambda pid, name, uid: self.locate(pid, uid))
        self.page_tree.cross_block_jump.connect(self.jump_block)
        self._refresh_cross_ref_tree()
        bar = self.addToolBar("工程参考")
        bar.setMovable(False)
        bar.addAction("复制", self.copy_selection).setShortcut("Ctrl+C")
        bar.addAction("全选导线", self.select_all).setShortcut("Ctrl+A")
        bar.addAction("适应图框", self.action_fit).setShortcut("F")
        self.search = QLineEdit()
        self.search.setPlaceholderText("页名、元件、线号、跨接点")
        self.search.setClearButtonEnabled(True)
        self.search.returnPressed.connect(self.find_next)
        self.search.textChanged.connect(self.reset_search)
        self.reset_search()
        bar.addWidget(self.search)
        bar.addAction("查找下一个", self.find_next).setShortcut("F3")
        bar.addAction("查找", self.search.setFocus).setShortcut("Ctrl+F")
        bar.addAction("全部图纸预览", self.preview_all)
        bar.addAction("柜体三维", self.preview_3d)
        bar.addAction("导出 PDF", self.action_export_pdf)
        bar.addAction("导出 DXF", self.action_export_dxf)
        if self.page_tree.current_page_id is not None:
            self._switch_page(self.page_tree.current_page_id)
        else:
            self.show_cover()
        self.statusBar().showMessage("只读参考    单击或框选元件、导线，Ctrl+C 复制，回到当前原理图 Ctrl+V 粘贴")
        QTimer.singleShot(0, self.action_fit)

    def _save_current_page(self):
        """导出接口中的保存步骤在只读窗口中跳过。"""

    def preview_all(self):
        from tempfile import TemporaryDirectory
        from .device_dialog import _AttachmentPreview
        from .import_progress import ExportProgress
        from .production import export_documents

        try:
            with TemporaryDirectory() as folder, ExportProgress(self, "准备全部图纸") as progress:
                path = Path(folder) / "全部图纸.pdf"
                render_db = self.db.reference_render_copy()
                try:
                    notes = export_documents(self, path, None, report=progress.stage,
                                             run_bg=progress.write, render_db=render_db)
                    data = path.read_bytes()
                finally:
                    render_db.conn.close()
            dialog = QDialog(self)
            dialog.setAttribute(Qt.WA_DeleteOnClose)
            dialog.setWindowTitle(f"{Path(self.db.path).name} · 全部图纸（只读）")
            dialog.resize(1050, 760)
            preview = _AttachmentPreview(dialog, read_only=True)
            QVBoxLayout(dialog).addWidget(preview)
            preview.show_file("全部图纸.pdf", data)
            dialog.show()
            if notes:
                self.statusBar().showMessage("  ".join(notes))
        except Exception as exc:
            QMessageBox.warning(self, "全部图纸预览", str(exc))

    def preview_3d(self):
        from .cabinet_3d import Cabinet3DWindow

        try:
            db = self.db.reference_render_copy()
            window = Cabinet3DWindow(db, parent=self)
            window.destroyed.connect(db.conn.close)
            window.setAttribute(Qt.WA_DeleteOnClose)
            window.b_add_label.hide()
            window.b_manage_label.hide()
            window.show()
        except Exception as exc:
            QMessageBox.warning(self, "柜体三维", str(exc))

    def show_cover(self):
        self._refresh_cover()
        self.stack.setCurrentWidget(self.cover_page)

    def _new_scene(self):
        scene = SchematicScene(parent=self, db=self.db)
        scene.set_read_only(True)
        scene._reference_pin_symbols = self._pin_symbols
        return scene

    def _switch_page(self, page_id, *, save_current=False):
        if self.current_page_id == page_id:
            self.stack.setCurrentWidget(self.view)
            return
        # 导出会临时切换背景和字体，始终在同一个场景中完成，避免污染浏览缓存。
        exporting = getattr(self.scene, "pdf_export_mode", False)
        if not exporting and self.current_page_id is not None:
            self.scene.clearSelection()
            self._recent_pages[self.current_page_id] = self.scene
            cached = self._recent_pages.pop(page_id, None)
            self.scene = cached if cached is not None else self._new_scene()
            self.view.setScene(self.scene)
            while len(self._recent_pages) > 4:
                _, old = self._recent_pages.popitem(last=False)
                old.deleteLater()
            if cached is not None:
                self.current_page_id = page_id
                self.stack.setCurrentWidget(self.view)
                self.action_fit()
                return
        elif exporting:
            old = self._recent_pages.pop(page_id, None)
            if old is not None:
                old.deleteLater()
        page = self.db.get_page(page_id)
        if not page:
            return
        self.stack.setCurrentWidget(self.view)
        self.current_page_id = self.scene.page_id = page_id
        self.scene.set_page_name(page["name"])
        self.scene.reload_frame(self.db.frame_cfg_for_page(page_id))
        self.scene._reference_wire_bounds = None
        self.scene.load_elements(page["elements"], self._resolve_part, page["wires"])
        self.scene.set_dividers(self.db.list_page_dividers(page_id))
        # 同步生成范围表，切页后立即导出也不依赖 Qt 延迟更新的场景索引。
        bounds = []
        for item in self.scene.items():
            if isinstance(item, WireItem):
                bounds.append((item.sceneBoundingRect(), item))
            if isinstance(item, (WireItem, DeviceItem, TextNoteItem, ShapeItem)):
                item.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self.scene._reference_wire_bounds = bounds
        self.action_fit()

    def copy_selection(self):
        if self.stack.currentWidget() is not self.view:
            return
        try:
            count = self.editor._copy_from_scene(self.scene, self._selected_wires(),
                                                 (id(self.db), self.current_page_id))
        except ValueError as exc:
            self.statusBar().showMessage(str(exc), 5000)
            return
        self.statusBar().showMessage(
            f"已复制 {count} 个图元，请回到当前原理图按 Ctrl+V" if count else "请先选中元件、导线、图形或文字", 5000)

    def select_all(self):
        for item in self.scene.items():
            if isinstance(item, WireItem):
                item.setSelected(True)

    def select_net(self, item):
        self.scene.clearSelection()
        for wire in item._connected_wires():
            wire.setSelected(True)

    def describe(self, item):
        part = item.part or {}
        self.statusBar().showMessage("  ·  ".join(str(part[k]) for k in
            ("cabinet_name", "name", "device_name", "part_number", "remark") if part.get(k)))

    def jump_block(self, pid, name):
        for entry in self.page_tree._cross_blocks:
            if entry["page_id"] == pid and entry["name"] == name:
                self.locate(pid, entry["uid"])
                break

    def locate(self, pid, uid):
        self.page_tree.select_page(pid)
        if self.current_page_id != pid or self.stack.currentWidget() is not self.view:
            self._switch_page(pid)
        self.scene.clearSelection()
        if not uid:
            self.action_fit()
            return
        item = (self.scene.find_wire_item(uid) or self.scene.find_device_item(uid)
                or self.scene.find_block_item(uid))
        if item:
            item.setSelected(True)
            self.view.centerOn(item)
            if isinstance(item, DeviceItem):
                self.describe(item)

    def reset_search(self):
        self.hits = None
        self.index = 0
        self.page_tree.set_find_pages(set())

    def find_next(self):
        term = self.search.text().strip().casefold()
        if not term:
            self.search.setFocus()
            return
        if self.hits is None:
            self.hits = []
            for page in self.db.list_pages():
                pid = page["id"]
                if term in page["name"].casefold():
                    self.hits.append((pid, None))
                for obj in page["wires"] + page["elements"]:
                    fields = [obj.get(k) for k in ("wire_designation", "cross_ref", "name")]
                    if obj.get("part_id"):
                        part = self._resolve_part(obj["part_id"])[0] or {}
                        fields.extend(part.get(k) for k in ("name", "device_name", "part_number"))
                    if any(term in str(value).casefold() for value in fields if value):
                        self.hits.append((pid, obj.get("uid")))
            self.page_tree.set_find_pages({pid for pid, _ in self.hits})
        if not self.hits:
            self.statusBar().showMessage("没有找到匹配项", 3000)
            return
        self.locate(*self.hits[self.index])
        self.statusBar().showMessage(f"查找结果  {self.index+1} / {len(self.hits)}")
        self.index = (self.index+1) % len(self.hits)
