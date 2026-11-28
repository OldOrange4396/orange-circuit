"""Persist user-adjustable splitters and table headers."""
from PySide6.QtCore import QByteArray, QEvent, QObject, QSettings, QTimer


class _RestoreSplitterOnShow(QObject):
    def __init__(self, splitter, state):
        super().__init__(splitter)
        self.state = state
        splitter.installEventFilter(self)

    def eventFilter(self, splitter, event):
        if event.type() == QEvent.Type.Show:
            QTimer.singleShot(0, self._restore)
        return False

    def _restore(self):
        splitter = self.parent()
        if splitter.isVisible():
            splitter.removeEventFilter(self)
            splitter.restoreState(self.state)
            self.deleteLater()


def remember_splitter(splitter, key):
    state = QSettings().value(key, type=QByteArray)
    if isinstance(state, QByteArray) and not state.isEmpty():
        _RestoreSplitterOnShow(splitter, state)
    splitter.splitterMoved.connect(
        lambda *_: QSettings().setValue(key, splitter.saveState()))


def remember_header(header, key):
    state = QSettings().value(key, type=QByteArray)
    if isinstance(state, QByteArray) and not state.isEmpty():
        header.restoreState(state)

    def save(*_):
        QSettings().setValue(key, header.saveState())

    header.sectionResized.connect(save)
    header.sectionMoved.connect(save)
