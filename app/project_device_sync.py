"""Synchronization of embedded general-library definitions and their Gallery assets."""

import sqlite3

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QMessageBox, QSplitter, QToolButton,
                               QVBoxLayout, QWidget)

from . import drawing_icons, i18n, theme
from .gallery import gallery
from .layout_state import remember_splitter


class CalledDevicePane(QWidget):
    def __init__(self, tree, sync, parent=None):
        super().__init__(parent)
        self.setObjectName("calledDevicePane")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 3, 9, 3)
        layout.setSpacing(2)
        header_row = QWidget()
        header_row.setObjectName("calledDeviceHeader")
        header = QHBoxLayout(header_row)
        header.setContentsMargins(3, 0, 3, 5)
        header.setSpacing(4)
        self.label = QLabel(i18n.tr("通用库调用零部件"))
        self.label.setProperty("sidebarHeading", True)
        self.label.setWordWrap(True)
        header.addWidget(self.label, 1)
        self.sync = QToolButton()
        self.sync.setObjectName("calledDeviceSyncButton")
        self.refresh_icon()
        self.sync.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.sync.setToolTip(i18n.tr("同步通用库调用零部件"))
        self.sync.setAccessibleName(self.sync.toolTip())
        self.sync.clicked.connect(sync)
        header.addWidget(self.sync)
        layout.addWidget(header_row)
        layout.addWidget(tree, 1)

    def refresh_icon(self):
        self.sync.setIcon(drawing_icons.tool_icon("sync"))
        theme.style_toolbar_button(self.sync)
        self.sync.setIconSize(QSize(18, 18))
        self.sync.setFixedSize(26, 24)

    def set_sync_available(self, available):
        self.sync.setEnabled(available)


def make_device_library_pages(trees, sync, splitter_key):
    """Give both tabs the same frame, with an adjustable second pane in the project tab."""
    pages = {}
    for scope in ("global", "project"):
        page = QSplitter(Qt.Orientation.Vertical)
        page.setProperty("librarySidebarPage", True)
        page.setContentsMargins(3, 3, 3, 3)
        page.setChildrenCollapsible(False)
        page.addWidget(trees[scope])
        pages[scope] = page
    project = pages["project"]
    project.setObjectName("calledDeviceSplit")
    project.setHandleWidth(7)
    called_panel = CalledDevicePane(trees["called"], sync)
    project.addWidget(called_panel)
    remember_splitter(project, splitter_key)
    return pages, called_panel


def confirm_called_device_sync(parent, db, *, on_open=False):
    title = i18n.tr("同步通用库调用零部件")
    changed = False
    declined = set()
    added = []
    while True:
        plan = db.called_device_sync_plan()
        automatic = [entry for entry in plan if not entry.requires_confirmation] if on_open else []
        if automatic:
            entries = automatic
        else:
            if added:
                _show_automatic_additions(parent, title, added)
                added.clear()
            entry = next((entry for entry in plan if entry.requires_confirmation
                          and entry.device_id not in declined), None)
            if entry is None:
                if not on_open and not changed and not declined:
                    QMessageBox.information(parent, title, i18n.tr("没有待处理的重复零部件。"))
                return changed
            if not _confirm_duplicate(parent, title, entry):
                declined.add(entry.device_id)
                continue
            entries = [entry]
        try:
            db.sync_called_devices(entries, gallery())
        except (OSError, ValueError, RuntimeError, sqlite3.DatabaseError) as exc:
            QMessageBox.warning(parent, title, i18n.trf("同步失败：{error}", error=exc))
            return changed
        changed = True
        if automatic:
            added.extend(entry for entry in automatic if entry.target is None)


def _show_automatic_additions(parent, title, entries):
    lines = [f"{entry.new_name} ({entry.part_number})" if entry.part_number else entry.new_name
             for entry in entries]
    notice = QMessageBox(
        QMessageBox.Icon.Information, title,
        i18n.trf("已自动添加 {n} 个零部件到通用设备库。", n=len(entries)),
        QMessageBox.StandardButton.Ok, parent)
    notice.setObjectName("calledDeviceAutomaticAdditions")
    notice.setInformativeText("\n".join(lines[:6]))
    if len(lines) > 6:
        notice.setDetailedText("\n".join(lines))
    notice.exec()


def _confirm_duplicate(parent, title, entry):
    question = i18n.trf(
        "本机通用设备库已有名称为「{name}」、物料型号为「{model}」的零部件，定义内容不同。",
        name=entry.project_name, model=entry.part_number or "—")
    prompt = QMessageBox(QMessageBox.Icon.Question, title, question,
        QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, parent)
    prompt.setObjectName("calledDeviceSyncChoice")
    prompt.setDefaultButton(QMessageBox.StandardButton.Cancel)
    prompt.setEscapeButton(QMessageBox.StandardButton.Cancel)
    prompt.button(QMessageBox.StandardButton.Ok).setText(i18n.tr("同步进通用设备库"))
    prompt.button(QMessageBox.StandardButton.Cancel).setText(i18n.tr("不同步进通用设备库"))
    while prompt.exec() == QMessageBox.StandardButton.Ok:
        confirm = QMessageBox(
            QMessageBox.Icon.Question, i18n.tr("确认同步通用库零部件"),
            i18n.trf("同步后，通用设备库中的零部件名称将为「{name}」。是否确认？",
                     name=entry.new_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, parent)
        confirm.setObjectName("calledDeviceSyncConfirmation")
        confirm.button(QMessageBox.StandardButton.Yes).setText(i18n.tr("是"))
        confirm.button(QMessageBox.StandardButton.No).setText(i18n.tr("否"))
        confirm.setDefaultButton(QMessageBox.StandardButton.No)
        confirm.setEscapeButton(QMessageBox.StandardButton.No)
        if confirm.exec() == QMessageBox.StandardButton.Yes:
            return True
    return False
