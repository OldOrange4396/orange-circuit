"""Keep the import progress visible while file processing runs off the GUI thread."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue

from PySide6.QtCore import QEventLoop, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QProgressBar, QVBoxLayout

from . import i18n

_layout_workers = ThreadPoolExecutor(max_workers=2, thread_name_prefix="layout-preview")


class LayoutLoadProgress(QProgressBar):
    """Run timed GUI stages and poll pure model work without blocking Qt."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setRange(0, 100)
        self.setFormat("%p%")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAccessibleName(i18n.tr("加载进度"))
        self.hide()
        self._stages = deque()
        self._pending = None
        self._timer = QTimer(self, singleShot=True)
        self._timer.timeout.connect(self._advance)

    def start(self, *stages):
        """A background stage prepares its worker on Qt, then applies the result on Qt."""
        self.cancel()
        self._stages = deque(stages)
        self.show_start()
        self._timer.start(0)

    def show_start(self):
        self.setValue(0)
        self.show()
        self.repaint()

    def report(self, value):
        if value > self.value():
            self.setValue(value)
            self.repaint()

    def cancel(self):
        self._timer.stop()
        self._stages.clear()
        if self._pending is not None:
            self._pending[0].cancel()
            self._pending = None
        self.hide()

    def _advance(self):
        try:
            if self._pending is not None:
                future, updates, value, apply_result = self._pending
                while not updates.empty():
                    self.report(updates.get_nowait())
                if not future.done():
                    self._timer.start(25)
                    return
                self._pending = None
                apply_result(future.result())
            elif self._stages:
                value, operation, *callbacks = self._stages.popleft()
                if self.value() == 0:
                    self.repaint()
                if callbacks:
                    updates = SimpleQueue()
                    future = _layout_workers.submit(operation(), updates.put)
                    self._pending = (future, updates, value, callbacks[0])
                    self._timer.start(25)
                    return
                operation()
            else:
                self.cancel()
                return
        except Exception:
            self.cancel()
            raise
        self.report(value)
        self._timer.start(100 if not self._stages else 0)


class _ImportWorker(QThread):
    progressed = Signal(int, str)

    def __init__(self, operation, report):
        super().__init__()
        self.operation = operation
        self.report = report
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = (self.operation(self.progressed.emit) if self.report
                           else self.operation())
        except Exception as exc:
            self.error = exc


class ImportProgress(QDialog):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr(title))
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        self.setMinimumWidth(360)
        layout = QVBoxLayout(self)
        self.message = QLabel()
        self.message.setWordWrap(True)
        self.bar = QProgressBar()
        layout.addWidget(self.message)
        layout.addWidget(self.bar)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.accept()
        self.deleteLater()

    def reject(self):
        # Let the import finish before the caller can switch its destination.
        pass

    def _update_progress(self, value, message):
        self.bar.setValue(value)
        self.message.setText(message)

    def report_gui_stage(self, value, message):
        """Show progress between stages that must render Qt widgets on the GUI thread."""
        self._update_progress(value, message)
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def run_stage(self, operation, *, report=True):
        """在后台线程执行耗时阶段（不重置当前进度条数值），保持界面响应。"""
        if report:
            self.bar.setRange(0, 100)
        worker = _ImportWorker(operation, report)
        loop = QEventLoop()
        worker.progressed.connect(self._update_progress)
        worker.finished.connect(loop.quit)
        if not self.isVisible():
            self.show()
        worker.start()
        loop.exec()
        worker.wait()
        if worker.error is not None:
            raise worker.error
        return worker.result

    def run(self, message, operation, *, report=False):
        self.message.setText(i18n.tr(message))
        self.bar.setRange(0, 100 if report else 0)
        self.bar.setValue(0)
        worker = _ImportWorker(operation, report)
        loop = QEventLoop()
        worker.progressed.connect(self._update_progress)
        worker.finished.connect(loop.quit)
        self.show()
        worker.start()
        loop.exec()
        worker.wait()
        if worker.error is not None:
            raise worker.error
        return worker.result


def run_import(parent, title, message, operation, *, report=False):
    with ImportProgress(parent, title) as progress:
        return progress.run(message, operation, report=report)


class ExportProgress(ImportProgress):
    """One modal progress bar per export, including multi-file exports."""

    def __enter__(self):
        self.show()
        self.stage(0, "正在准备导出…")
        return self

    def stage(self, value, message):
        self.report_gui_stage(value, i18n.tr(message))

    def write(self, operation):
        """Only pass file work that needs no widgets or database connection."""
        return self.run_stage(operation, report=False)

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                self.stage(100, "导出完成")
        finally:
            super().__exit__(exc_type, exc, traceback)
