"""Image assets shared by the schematic and harness drawing windows."""
import os
import time

from PySide6.QtCore import QBuffer, QByteArray, QMimeData, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QDrag, QIcon, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox,
                               QToolButton, QVBoxLayout, QWidget)

from . import i18n, theme
from .canvas import SchematicView
from .drawing_icons import tool_icon
from .gallery import gallery, record_import, type_of_name
from .gallery_ui import pick_gallery_files
from .import_progress import ImportProgress
from .project_filenames import project_filename, project_import_location

IMAGE_ASSET_MIME = SchematicView._IMAGE_MIME
CAPTURE_HIDE_KEY = "ui/capture_hide_windows"


class ImageAssetLibrary:
    _asset_import_source = "原理图 · 导入图形"

    def _asset_library_available(self):
        return self.db is not None

    def _asset_icon(self, kind):
        return theme.gallery_icon() if kind == "gallery" else tool_icon(kind)

    def _build_image_asset_library(self):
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
            mime.setData(IMAGE_ASSET_MIME, str(aid).encode())
            drag = QDrag(self.asset_list)
            drag.setMimeData(mime)
            ic = item.icon()
            if not ic.isNull():
                drag.setPixmap(ic.pixmap(40, 40))
            drag.exec(Qt.DropAction.CopyAction)

        self.asset_list.startDrag = _start_asset_drag
        asset_bar = QHBoxLayout()
        asset_bar.setContentsMargins(4, 4, 4, 2)
        b_asset_add = QToolButton()
        b_asset_add.setText("导入图形…")
        b_asset_add.setToolTip("从本地选择图片，加入图片素材库（随工程保存）")
        b_asset_add.clicked.connect(lambda: self._import_image_asset())
        b_asset_gallery = QToolButton()
        b_asset_gallery.setText("从图库导入…")
        b_asset_gallery.setIcon(theme.gallery_icon())
        b_asset_gallery.setToolTip("从本地图库选择图片，加入图片素材库（与本地导入同一条链路）")
        b_asset_gallery.clicked.connect(self._import_image_asset_from_gallery)
        b_asset_capture = QToolButton()
        b_asset_capture.setText("截图")
        b_asset_capture.setToolTip("框选屏幕区域，加入图片素材库并保存到图库的“截取的图片”文件夹")
        capture_menu = QMenu(b_asset_capture)
        self._capture_hide_action = capture_menu.addAction(i18n.tr("截图时隐藏软件窗口"))
        self._capture_hide_action.setCheckable(True)
        self._capture_hide_action.toggled.connect(
            lambda checked: QSettings().setValue(CAPTURE_HIDE_KEY, checked))
        capture_menu.aboutToShow.connect(self._sync_capture_menu)
        b_asset_capture.setMenu(capture_menu)
        b_asset_capture.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        b_asset_capture.clicked.connect(self._capture_image_asset)
        b_asset_del = QToolButton()
        b_asset_del.setText("删除")
        b_asset_del.setToolTip("删除图片素材库中选中的图片")
        b_asset_del.clicked.connect(self._delete_selected_asset)
        self._asset_icon_buttons = [(b_asset_add, "image"), (b_asset_gallery, "gallery"),
                                    (b_asset_capture, "capture"), (b_asset_del, "delete")]
        for button, kind in self._asset_icon_buttons:
            button.setIcon(self._asset_icon(kind))
            button.setIconSize(QSize(20, 20))
            button.setFixedSize(28, 28)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            button.setAccessibleName(button.text())
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            if button is b_asset_capture:
                theme.style_toolbar_button(button)
            asset_bar.addWidget(button)
        asset_bar.addStretch(1)
        asset_page = QWidget()
        av = QVBoxLayout(asset_page)
        av.setContentsMargins(0, 0, 0, 0)
        av.addLayout(asset_bar)
        av.addWidget(self.asset_list, 1)
        asset_hint = QLabel("拖动素材到图纸即可放置，右下角手柄可调大小")
        asset_hint.setWordWrap(True)
        asset_hint.setContentsMargins(6, 2, 6, 4)
        asset_hint.setStyleSheet("color:palette(mid);")
        av.addWidget(asset_hint)
        self.asset_page = asset_page      # 导入图片后需要切到该页签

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

    def _import_image_asset(self, paths=None):
        """导入图片到素材库（统一转 PNG 保存，随工程文件一起存放）。

        paths 为空时弹出本地文件选择；从图库导入时传入图库里的真实文件路径，
        之后的读取 / 转 PNG / 入库流程与本地导入完全一致。
        """
        if not self._asset_library_available():
            return
        if paths is None:
            paths, _sel = QFileDialog.getOpenFileNames(
                self, "导入图形", project_import_location(self.db), self.IMAGE_FILTER)
        if not paths:
            return
        def prepare_asset(path):
            img = self._load_image_for_asset(path)
            if img.isNull():
                return None
            buf = QBuffer()
            buf.open(QBuffer.OpenModeFlag.WriteOnly)
            if not img.save(buf, "PNG"):
                return None
            record_import(path, self._asset_import_source)
            return bytes(buf.data())

        added = 0
        failed = []
        with ImportProgress(self, "导入图形") as progress:
            for index, path in enumerate(paths, 1):
                filename = os.path.basename(path)
                png = progress.run(i18n.trf("正在导入图片（{index}/{total}）：{file}",
                                           index=index, total=len(paths), file=filename),
                                   lambda: prepare_asset(path))
                if png is None:
                    failed.append(filename)
                    continue
                name = project_filename(self.db, os.path.splitext(filename)[0] or "图片")
                self.db.add_image_asset(name, png)
                added += 1
        if failed:
            QMessageBox.warning(self, "导入图形", i18n.trf(
                "无法读取图片：{file}", file="\n".join(failed)))
        if added:
            self._asset_library_changed()
            self._show_asset_library()
            self.statusBar().showMessage(
                i18n.trf("已导入 {n} 张图片到素材库", n=added), 4000)

    def _sync_capture_menu(self):
        self._capture_hide_action.setChecked(QSettings().value(CAPTURE_HIDE_KEY, False, type=bool))

    def _capture_image_asset(self):
        if not self._asset_library_available() or getattr(self, "_capture_pending", False):
            return
        self._capture_pending = True
        self._capture_hidden_windows = []
        if QSettings().value(CAPTURE_HIDE_KEY, False, type=bool):
            self._capture_hidden_windows = [
                window for window in QApplication.topLevelWidgets()
                if window.isVisible() and not window.isMinimized()
                and window.windowType() not in (Qt.WindowType.Popup, Qt.WindowType.ToolTip)]
            for window in self._capture_hidden_windows:
                window.hide()
        # 隐藏窗口时留出桌面重绘时间，避免截图残影。
        QTimer.singleShot(250 if self._capture_hidden_windows else 0, self._finish_image_capture)

    def _finish_image_capture(self):
        from .screen_capture import capture_screen_region
        image, error = None, None
        try:
            image = capture_screen_region()
        except Exception as exc:
            error = exc
        finally:
            self._capture_pending = False
            for window in self._capture_hidden_windows:
                window.show()
            self._capture_hidden_windows = []
            self.raise_()
            self.activateWindow()
        if error is not None:
            QMessageBox.warning(self, "截图失败", str(error))
        elif image is not None and not image.isNull():
            self._store_captured_image(image)

    def _store_captured_image(self, image):
        if self.db is None:
            return
        name = time.strftime("截图_%Y%m%d_%H%M%S")
        raw = QByteArray()
        buffer = QBuffer(raw)
        buffer.open(QBuffer.OpenModeFlag.WriteOnly)
        encoded = image.save(buffer, "PNG")
        buffer.close()
        if not encoded:
            QMessageBox.warning(self, "截图失败", "无法保存截图图片。")
            return
        try:
            gallery().add_screenshot(name + ".png", bytes(raw))
            aid = self.db.add_image_asset(name, bytes(raw))
        except Exception as exc:
            QMessageBox.warning(self, "保存截图失败", str(exc))
            return
        self._asset_library_changed()
        self._show_asset_library()
        for row in range(self.asset_list.count()):
            item = self.asset_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == aid:
                self.asset_list.setCurrentItem(item)
                self.asset_list.scrollToItem(item)
                break
        self.statusBar().showMessage(i18n.tr("截图已加入图片素材库，并保存到图库/图片/截取的图片"), 5000)

    def _import_image_asset_from_gallery(self):
        """从本地图库导入图片到图片素材库。"""
        picked = pick_gallery_files(self, multi=True, types=("image",),
                                    title="从图库导入图形")
        if not picked:
            return
        paths = [p for p in picked if type_of_name(p) == "image"]
        if not paths:
            QMessageBox.information(
                self, "从图库导入图形",
                "所选条目不是图片。图片素材库只接受图片文件，DXF / STP 请使用对应的导入功能。")
            return
        self._import_image_asset(paths)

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
        self._asset_library_changed(aid)

    def _on_asset_double_clicked(self, item):
        if item is None or self.db is None:
            return
        self._open_asset_editor(item.data(Qt.ItemDataRole.UserRole))

    def _open_asset_editor(self, asset_id):
        """打开图片素材配置页（旋转/翻转/亮度/对比度）。"""
        if self.db is None or asset_id is None:
            return
        from .main_window import ImageAssetDialog

        dlg = ImageAssetDialog(self.db, asset_id, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._asset_library_changed(asset_id)

    def _asset_menu(self, pos):
        """图片素材库右键菜单：导入 / 编辑 / 重命名 / 删除。"""
        item = self.asset_list.itemAt(pos) if hasattr(self, "asset_list") else None
        menu = QMenu(self)
        act_add = menu.addAction(self._asset_icon("image"), "导入图形…")
        act_gallery = menu.addAction(theme.gallery_icon(), "从图库导入…")
        act_capture = menu.addAction(self._asset_icon("capture"), "截图…")
        act_edit = menu.addAction("编辑图片…") if item is not None else None
        act_rename = menu.addAction("重命名…") if item is not None else None
        act_del = menu.addAction(self._asset_icon("delete"), "删除") if item is not None else None
        chosen = menu.exec(self.asset_list.viewport().mapToGlobal(pos))
        if chosen is act_add:
            self._import_image_asset()
        elif chosen is act_gallery:
            self._import_image_asset_from_gallery()
        elif chosen is act_capture:
            self._capture_image_asset()
        elif act_edit is not None and chosen is act_edit:
            self._open_asset_editor(item.data(Qt.ItemDataRole.UserRole))
        elif act_rename is not None and chosen is act_rename and self.db is not None:
            aid = item.data(Qt.ItemDataRole.UserRole)
            name, ok = QInputDialog.getText(self, "重命名图片素材", "名称：",
                                           text=item.text())
            if ok and name.strip():
                self.db.rename_image_asset(aid, name.strip())
                self._asset_library_changed()
        elif act_del is not None and chosen is act_del:
            self.asset_list.setCurrentItem(item)
            self._delete_selected_asset()

