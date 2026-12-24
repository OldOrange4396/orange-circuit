"""Publish numbered read-only drawings and remove selected snapshots."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from . import project_releases as releases
from .import_progress import ExportProgress

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox,
                               QFileDialog, QHBoxLayout, QInputDialog, QLabel, QPushButton, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QVBoxLayout)


def publish(window):
    db, page_id = window.db, window.current_page_id
    title = "发布图纸为正式版"
    try:
        previous, count = releases.status(db)
        name = window._project_file_stem()
        if count >= db.ARCHIVE_LIMIT:
            QMessageBox.information(window, title, "已保存 999 个正式版。请先在“文件 → 删除正式版图纸”中删除旧版。")
            return
        last = "V" + previous if previous else "暂无编号"
        prompt = (f"工程  {name}\n上次发布  {last}    已保存 {count} / {db.ARCHIVE_LIMIT} 版\n"
                  "请输入版本号，例如 1 或 1.2。同号发布会保留两份快照。")
        value = ""
        while True:
            value, ok = QInputDialog.getText(window, title, prompt, text=value)
            if not ok:
                return
            try:
                version = db.checked_archive_version(value, previous)
                break
            except ValueError as exc:
                QMessageBox.warning(window, title, str(exc))
        if QMessageBox.question(window, title,
                f"确定将整个工程“{name}”发布为 V{version} 吗？\n本次包含全部原理图、线束图、开孔图和布局图。"
                ) != QMessageBox.StandardButton.Yes:
            return
        if window.db is not db or window.current_page_id != page_id or window._archive_view is not None:
            raise ValueError("当前图纸已切换，请重新发布。")
        window._save_current_page()
        from .cabinet_text_style import persist_project_text_styles
        persist_project_text_styles(db)
        harness = window._harness_win
        if harness is not None and harness.db is db:
            harness._save_state()
        db.snapshot_project_devices()
        publish_project(window, version, name)
    except Exception as exc:
        QMessageBox.warning(window, title, str(exc))
        return
    window.statusBar().showMessage(f"已发布正式版 V{version}，可在“文件 → 查阅正式版图纸”中查看。", 8000)


def remove_archives(window):
    db = window.db
    title = "删除正式版图纸"
    rows = [dict(row, page_id=None) for row in releases.list_releases(db)] + db.list_page_archives()
    if not rows:
        QMessageBox.information(window, title, "暂无正式版图纸。")
        return
    active = (window._archive_view or {}).get("archive", {})
    dlg = QDialog(window)
    dlg.setWindowTitle(title)
    dlg.resize(620, 460)
    layout = QVBoxLayout(dlg)
    pages = QComboBox()
    pages.addItem("整套工程正式版", None)
    names = {p["id"]: p["name"] for p in db.list_all_pages()}
    for pid in dict.fromkeys(row["page_id"] for row in rows):
        if pid is None:
            continue
        pages.addItem(f"旧单页 · {names.get(pid, '已移除图纸')}  (#{pid})", pid)
    layout.addWidget(pages)
    search = QLineEdit()
    search.setPlaceholderText("搜索图纸名称、版本号或发布时间")
    layout.addWidget(search)
    items = QListWidget()
    items.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
    layout.addWidget(items)
    layout.addWidget(QLabel("按 Ctrl 或 Shift 可多选。删除后原图及其他版本保持不变，历史最高版本号保留。"))
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
    delete = buttons.addButton("删除选中版本", QDialogButtonBox.ButtonRole.DestructiveRole)
    buttons.rejected.connect(dlg.reject)
    layout.addWidget(buttons)

    def refresh(*_):
        items.clear()
        selected = pages.currentData()
        for row in rows:
            if selected != row["page_id"]:
                continue
            label = f"#{row['id']}  {row['name']}"
            if not row["version"]:
                label += "  [旧版未编号]"
            if search.text().strip().casefold() not in label.casefold():
                continue
            item = QListWidgetItem(label, items)
            item.setData(Qt.ItemDataRole.UserRole, row["id"])
            if selected is not None and row["id"] == active.get("id"):
                item.setText(label + "  [正在查阅，请先关闭查阅]")
                item.setFlags(Qt.ItemFlag.NoItemFlags)
        delete.setEnabled(False)

    def confirm():
        chosen = items.selectedItems()
        if not chosen:
            return
        whole = pages.currentData() is None
        ids = [item.data(Qt.ItemDataRole.UserRole) for item in chosen]
        summary = "\n".join(item.text() for item in chosen[:5])
        if len(ids) > 5:
            summary += "\n…"
        if QMessageBox.question(dlg, title, f"确认删除以下 {len(ids)} 份{'整套工程' if whole else '单页'}正式版？删除后无法撤销。\n\n{summary}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        if window.db is not db:
            dlg.reject()
            return
        try:
            releases.remove(db, ids if whole else [], [] if whole else ids)
        except sqlite3.Error as exc:
            QMessageBox.warning(dlg, title, str(exc))
            return
        window.statusBar().showMessage(f"已删除 {len(ids)} 份正式版图纸。", 5000)
        dlg.accept()

    pages.currentIndexChanged.connect(refresh)
    search.textChanged.connect(refresh)
    items.itemSelectionChanged.connect(lambda: delete.setEnabled(bool(items.selectedItems())))
    delete.clicked.connect(confirm)
    pages.setCurrentIndex(0 if rows[0]["page_id"] is None else 1)
    refresh()
    dlg.exec()
    dlg.deleteLater()


def publish_project(window, version, name):
    from .production import export_documents
    db = window.db
    revision = db.conn.execute("PRAGMA main.data_version").fetchone()[0]
    cover = window.center_stack.currentIndex() == 2
    try:
        with TemporaryDirectory() as folder, ExportProgress(window, "发布整套正式版") as bar:
            pdf = Path(folder) / "drawings.pdf"
            notes = export_documents(window, pdf, None, run_bg=bar.write,
                                     report=lambda pct, msg: bar.stage(int(pct * .92), msg))
            bar.stage(93, "正在保存整套工程、设备和图纸…")
            releases.publish_files(db, version, name, pdf, Path(folder) / "project.ocdb", revision=revision)
    finally:
        if cover:
            window.center_stack.setCurrentIndex(2)
            window.page_tree.select_cover()
    if notes:
        QMessageBox.information(window, "正式版预览说明", "工程数据已保存。以下柜体尺寸不完整，"
                                "其孔位和布局无法生成预览。\n" + "\n".join(notes))


def view_release(window, entry):
    from .device_dialog import _AttachmentPreview
    import pymupdf

    db, rid = window.db, entry["id"]
    dlg = QDialog(window)
    dlg.setWindowTitle("只读查阅 · " + entry["name"])
    dlg.resize(1100, 780)
    layout = QVBoxLayout(dlg)
    bar = QHBoxLayout()
    layout.addLayout(bar)
    preview = _AttachmentPreview(dlg, read_only=True)
    layout.addWidget(preview, 1)
    try:
        data = b"".join(releases.content(db, rid, "pdf"))
        with pymupdf.open(stream=data, filetype="pdf") as document:
            for level, title, page in document.get_toc():
                if level == 1:
                    button = QPushButton(title)
                    button.clicked.connect(lambda _, n=page: preview.page.setValue(n))
                    bar.addWidget(button)
        preview.show_file("正式版.pdf", data)
    except Exception as exc:
        preview.image.set_text(f"无法显示图纸预览，可尝试另存工程。\n{exc}")

    def save(kind, suffix):
        path, _ = QFileDialog.getSaveFileName(dlg, "另存为新文件",
            f"工程正式版_V{entry['version']}{suffix}", f"文件 (*{suffix})")
        if not path:
            return
        if not path.lower().endswith(suffix):
            path += suffix
        try:
            releases.save_copy(db, rid, kind, path)
        except FileExistsError:
            QMessageBox.warning(dlg, "另存失败", "请使用新文件名，避免覆盖现有工程或图纸。")
        except Exception as exc:
            QMessageBox.warning(dlg, "另存失败", str(exc))
        else:
            QMessageBox.information(dlg, "另存完成", f"已保存到 {path}")

    bar.addStretch()
    for label, kind, suffix in (("另存整套 PDF…", "pdf", ".pdf"), ("另存完整工程…", "project", ".ocdb")):
        button = QPushButton(label)
        button.clicked.connect(lambda _, k=kind, s=suffix: save(k, s))
        bar.addWidget(button)
    close = QPushButton("关闭查阅")
    close.clicked.connect(dlg.accept)
    bar.addWidget(close)
    dlg.exec()
    dlg.deleteLater()
