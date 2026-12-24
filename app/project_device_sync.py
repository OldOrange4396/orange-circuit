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
    try:
        plan = db.called_device_sync_plan()
        if not plan:
            if not on_open:
                QMessageBox.information(parent, title, "没有待同步的零部件。")
            return False
        db.sync_called_devices(plan, gallery())
    except (OSError, ValueError, RuntimeError, sqlite3.DatabaseError) as exc:
        QMessageBox.warning(parent, title, i18n.trf("同步失败：{error}", error=exc))
        return False
    added = sum(entry.target is None for entry in plan)
    conflicts = sum(entry.is_conflict for entry in plan)
    message = f"已同步 {len(plan)} 个零部件，新增 {added} 个，其中同名同物料号冲突 {conflicts} 个。"
    if on_open:
        parent.statusBar().showMessage(message, 7000)
    else:
        QMessageBox.information(parent, title, message)
    return True
