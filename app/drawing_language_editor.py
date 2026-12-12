"""In-app editor for project drawing translations."""
from time import monotonic

from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QHeaderView, QHBoxLayout,
    QPushButton, QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from . import i18n, theme
from .drawing_languages import CATEGORIES, PAGE_COLUMN, SOURCE_COLUMN


class DrawingLanguageTable(QTableWidget):
    def paintEvent(self, event):
        super().paintEvent(event)
        header = self.horizontalHeader()
        painter = QPainter(self.viewport())
        painter.setPen(QColor(theme.palette(theme.current())["gridline"]))
        for column in range(header.count() - 1):
            x = header.sectionViewportPosition(column) + header.sectionSize(column) - 1
            painter.drawLine(x, event.rect().top(), x, event.rect().bottom())
        painter.end()


class DrawingLanguageEditor(QDialog):
    def __init__(self, window, languages):
        super().__init__(window)
        self.window = window
        self.languages = languages
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(i18n.tr("多语言编辑"))
        self.resize(850, 560)
        layout = QVBoxLayout(self)
        tabs = self._new_tabs()
        layout.addWidget(tabs)
        self.category_tabs = {}
        self.tables = {}
        self._snapshots = {}
        self._structure = None
        self._source_revision = None
        self._scene_revision = 0
        self._last_scroll = -1.0
        window.scene.page_changed.connect(self._mark_sources_changed)
        for category, name in CATEGORIES.items():
            child_tabs = self._new_tabs()
            self.category_tabs[category] = child_tabs
            tabs.addTab(child_tabs, i18n.tr(name))
        self.mode = QComboBox()
        self.mode.addItem(i18n.tr("简化模式"), False)
        self.mode.addItem(i18n.tr("全部文字模式"), True)
        self.mode.currentIndexChanged.connect(self._update_rows)
        tabs.setCornerWidget(self.mode, Qt.Corner.TopRightCorner)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        footer = QHBoxLayout()
        export_button = QPushButton(i18n.tr("导出图纸文字表…"))
        export_button.clicked.connect(lambda: window._export_drawing_languages(
            dialog_parent=self, include_all=bool(self.mode.currentData())))
        footer.addWidget(export_button)
        import_button = QPushButton(i18n.tr("导入图纸文字表…"))
        import_button.clicked.connect(lambda: window._import_drawing_languages(dialog_parent=self))
        footer.addWidget(import_button)
        footer.addStretch()
        footer.addWidget(buttons)
        layout.addLayout(footer)
        timer = QTimer(self)
        timer.timeout.connect(self.refresh)
        timer.start(1000)
        self.refresh()

    def refresh(self):
        if self.window.db is not self.languages.db:
            self.close()
            return
        if (monotonic() - self._last_scroll < 0.3
                or any(table.state() == QAbstractItemView.State.EditingState
                       or table.verticalScrollBar().isSliderDown()
                       or table.horizontalScrollBar().isSliderDown()
                       for table in self.tables.values())):
            return
        revision = self._drawing_revision()
        if revision == self._source_revision:
            return
        harness = self.window._harness_win
        doc = None
        if harness is not None and harness.db is self.languages.db:
            harness._save_active_into_doc()
            doc = harness._doc
        pages = self.window._all_pages_with_current()
        drawings = self.languages.collect_pages(pages=pages, harness=doc, include_all=True)
        folders = {folder["id"]: folder for folder in self.languages.db.list_folders()}
        cabinets = {cabinet["id"]: cabinet["name"] for cabinet in self.languages.db.list_cabinets()}
        page_cabinets = {page["id"]: self.window._page_cabinet_id(page, folders)
                         for page in pages}
        # Keep cabinet tabs in project order, followed by pages outside a cabinet.
        by_cabinet = {}
        for cabinet_id in (*cabinets, None):
            keys = tuple(key for key in drawings if key[0] == "schematic"
                         and (page_cabinets.get(key[1]) if page_cabinets.get(key[1]) in cabinets
                              else None) == cabinet_id)
            if keys:
                by_cabinet[cabinet_id] = keys
        harness_keys = tuple(key for key in drawings if key[0] == "harness")
        structure = (tuple((key, name) for key, (name, _) in drawings.items()),
                     tuple(cabinets.items()), tuple(by_cabinet.items()))
        if self._structure != structure:
            self._rebuild_tabs(drawings, cabinets, by_cabinet, harness_keys)
            self._structure = structure

        self._drawings = drawings
        self._page_cabinets = page_cabinets
        self._cabinets = cabinets
        self._source_revision = revision
        self._update_rows()

    def _drawing_revision(self):
        conn = self.languages.db.conn
        return (self._scene_revision, self.window.current_page_id, conn.total_changes,
                conn.execute("PRAGMA main.data_version").fetchone()[0],
                conn.execute("PRAGMA glib.data_version").fetchone()[0])

    def _mark_sources_changed(self):
        self._scene_revision += 1

    def _record_scroll(self):
        self._last_scroll = monotonic()

    def _update_rows(self):
        names = self.languages.names[1:]
        read_only = bool(self.mode.currentData())
        for key, (page_name, entries) in self._drawings.items():
            category, page_id = key
            cabinet_name = (self._cabinets.get(self._page_cabinets.get(page_id))
                            if category == "schematic" else "")
            page_label = " / ".join(filter(None, (cabinet_name, page_name)))
            if read_only:
                rows = tuple(
                    (raw, *(self.languages.translated_text(
                        category, raw, name, connector_title=entry.connector_title) or ""
                            if entry.source else "" for name in names), page_label)
                    for raw, entry in entries.items())
            else:
                sources = dict.fromkeys(entry.source for entry in entries.values() if entry.source)
                rows = tuple((source, *(self.languages.translations[name].get(category, {}).get(
                    source, "") for name in names), page_label) for source in sources)
            self._populate(key, self.tables[key], (SOURCE_COLUMN, *names, PAGE_COLUMN), rows,
                           read_only=read_only)

    @staticmethod
    def _new_tabs():
        tabs = QTabWidget()
        tabs.setObjectName("drawingLanguageTabs")
        tabs.tabBar().setDrawBase(False)
        return tabs

    def _new_table(self):
        table = DrawingLanguageTable()
        table.setObjectName("drawingLanguageTable")
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        table.verticalScrollBar().valueChanged.connect(self._record_scroll)
        table.horizontalScrollBar().valueChanged.connect(self._record_scroll)
        return table

    def _rebuild_tabs(self, drawings, cabinets, by_cabinet, harness_keys):
        self.tables.clear()
        self._snapshots.clear()
        schematic = self.category_tabs["schematic"]
        selected_cabinet = schematic.tabText(schematic.currentIndex())
        selected_pages = {
            schematic.tabText(index): page_tabs.tabText(page_tabs.currentIndex())
            for index in range(schematic.count())
            if (page_tabs := schematic.widget(index)) is not None
        }
        self._clear_tabs(schematic)
        for cabinet, keys in by_cabinet.items():
            page_tabs = self._new_tabs()
            label = cabinets.get(cabinet, i18n.tr("未归属柜子"))
            schematic.addTab(page_tabs, label)
            for key in keys:
                self._add_table(page_tabs, key, drawings[key][0])
            self._restore_tab(page_tabs, selected_pages.get(label))
        self._restore_tab(schematic, selected_cabinet)

        harness = self.category_tabs["harness"]
        selected_harness = harness.tabText(harness.currentIndex())
        self._clear_tabs(harness)
        for key in harness_keys:
            self._add_table(harness, key, drawings[key][0])
        self._restore_tab(harness, selected_harness)

    @staticmethod
    def _clear_tabs(tabs):
        while tabs.count():
            child = tabs.widget(0)
            tabs.removeTab(0)
            child.deleteLater()

    @staticmethod
    def _restore_tab(tabs, name):
        for index in range(tabs.count()):
            if tabs.tabText(index) == name:
                tabs.setCurrentIndex(index)
                break

    def _add_table(self, tabs, key, name):
        table = self._new_table()
        table.itemChanged.connect(lambda item: self._edit(key, item))
        self.tables[key] = table
        tabs.addTab(table, name)

    def _populate(self, key, table, headers, rows, *, read_only=False):
        if self._snapshots.get(key) == (headers, rows, read_only):
            return
        self._snapshots[key] = headers, rows, read_only
        with QSignalBlocker(table):
            table.setColumnCount(len(headers))
            labels = [i18n.tr(headers[0]), *headers[1:-1], i18n.tr(headers[-1])]
            table.setHorizontalHeaderLabels(labels)
            table.setRowCount(len(rows))
            for row, values in enumerate(rows):
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    if read_only or column in (0, len(values) - 1):
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    table.setItem(row, column, item)

    def _edit(self, key, item):
        table = self.tables[key]
        if (self.mode.currentData() or item.column() in (0, table.columnCount() - 1)
                or self.window.db is not self.languages.db):
            return
        source = table.item(item.row(), 0).text()
        language = table.horizontalHeaderItem(item.column()).text()
        previous_revision = self._drawing_revision()
        self.languages.set_translation(key[0], source, language, item.text())
        if previous_revision == self._source_revision:
            self._source_revision = self._drawing_revision()
        self.window._refresh_drawing_language()
        self._update_rows()
