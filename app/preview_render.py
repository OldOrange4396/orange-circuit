"""Keep expensive preview rendering off the Qt event thread."""

import logging

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot


class _RenderSignals(QObject):
    finished = Signal(object, object)


class _RenderJob(QRunnable):
    def __init__(self, request, render, args):
        super().__init__()
        self.request = request
        self.render = render
        self.args = args
        self.signals = _RenderSignals()

    def run(self):
        frame = None
        try:
            frame = self.render(*self.args)
        except Exception:
            logging.getLogger(__name__).exception("Unable to render preview")
        self.signals.finished.emit(self.request, frame)


class PreviewRender(QObject):
    """Start at most one frame per view. The next paint uses the latest camera."""

    def __init__(self, view):
        super().__init__(view)
        self._view = view
        self._running = False
        self.completed = None
        self._frame = None

    def frame(self, group, key, render, *args):
        request = (group, key)
        if not self._running and request != self.completed:
            self._running = True
            job = _RenderJob(request, render, args)
            job.signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
            QThreadPool.globalInstance().start(job)
        if self.completed is not None and self.completed[0] == group:
            return self._frame
        return None

    @Slot(object, object)
    def _finished(self, request, frame):
        self._running = False
        self.completed = request
        self._frame = frame
        self._view.update()
