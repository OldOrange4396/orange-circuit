"""In-app editor for project drawing translations."""
from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from . import i18n
from .drawing_languages import CATEGORIES, PAGE_COLUMN, SOURCE_COLUMN


class DrawingLanguageEditor(QDialog):
    def __init__(self, window, languages):
        super().__init__(window)
        self.window = window
        self.languages = languages
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(i18n.tr("多语言编辑"))
        self.resize(850, 560)
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        self.tables = {}
        self._snapshots = {}
        for category, name in CATEGORIES.items():
            table = QTableWidget()
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            table.itemChanged.connect(lambda item, cat=category: self._edit(cat, item))
            self.tables[category] = table
            tabs.addTab(table, i18n.tr(name))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        timer = QTimer(self)
        timer.timeout.connect(self.refresh)
        timer.start(1000)
        self.refresh()

    def refresh(self):
        if self.window.db is not self.languages.db:
            self.close()
            return
        if any(table.state() == QAbstractItemView.State.EditingState
               for table in self.tables.values()):
            return
        harness = self.window._harness_win
        doc = None
        if harness is not None and harness.db is self.languages.db:
            harness._save_active_into_doc()
            doc = harness._doc
        sources = self.languages.collect(pages=self.window._all_pages_with_current(), harness=doc)
        names = self.languages.names[1:]
        for category, table in self.tables.items():
            rows = tuple((source, *(self.languages.translations[name].get(category, {}).get(
                source, "") for name in names), " / ".join(sources[category][source]))
                         for source in sources[category])
            if self._snapshots.get(category) == (names, rows):
                continue
            self._snapshots[category] = names, rows
            with QSignalBlocker(table):
                table.setColumnCount(2 + len(names))
                table.setHorizontalHeaderLabels([i18n.tr(SOURCE_COLUMN), *names, i18n.tr(PAGE_COLUMN)])
                table.setRowCount(len(rows))
                for row, values in enumerate(rows):
                    for column, value in enumerate(values):
                        item = QTableWidgetItem(value)
                        if column in (0, len(values) - 1):
                            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                        table.setItem(row, column, item)

    def _edit(self, category, item):
        table = self.tables[category]
        if (item.column() in (0, table.columnCount() - 1)
                or self.window.db is not self.languages.db):
            return
        source = table.item(item.row(), 0).text()
        language = table.horizontalHeaderItem(item.column()).text()
        self.languages.set_translation(category, source, language, item.text())
        names, rows = self._snapshots[category]
        row, column = item.row(), item.column()
        values = rows[row]
        updated = values[:column] + (item.text(),) + values[column + 1:]
        self._snapshots[category] = names, rows[:row] + (updated,) + rows[row + 1:]
        self.window._refresh_drawing_language()
