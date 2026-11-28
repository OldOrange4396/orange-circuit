"""本次运行与当前项目的累计工作计时。

用进程级单调时钟计算，不依赖窗口焦点或 QTimer 的累计误差；
“工作计时”统计本次软件运行时间，“总计时”按工程累计保存。
"""
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel

from . import i18n

ENABLED_KEY = "ui/work_timer_enabled"
_SESSION_START = time.monotonic()
_SESSION_BASE = 0.0
_PROJECT_BASE = 0
_PROJECT_START = None
_PROJECT_VISIBLE = False


def elapsed_seconds():
    running_seconds = 0.0 if _SESSION_START is None else time.monotonic() - _SESSION_START
    return max(0, int(_SESSION_BASE + running_seconds))


def set_session_enabled(enabled):
    global _SESSION_START, _SESSION_BASE
    if enabled and _SESSION_START is None:
        _SESSION_START = time.monotonic()
    elif not enabled and _SESSION_START is not None:
        _SESSION_BASE += time.monotonic() - _SESSION_START
        _SESSION_START = None


def start_project(total_seconds=0):
    """开始当前工程的累计计时；total_seconds 是之前已保存的总时长。"""
    global _PROJECT_BASE, _PROJECT_START, _PROJECT_VISIBLE
    try:
        _PROJECT_BASE = max(0, int(total_seconds or 0))
    except (TypeError, ValueError):
        _PROJECT_BASE = 0
    _PROJECT_START = time.monotonic()
    _PROJECT_VISIBLE = True


def project_elapsed_seconds():
    if _PROJECT_START is None:
        return _PROJECT_BASE
    return max(0, _PROJECT_BASE + int(time.monotonic() - _PROJECT_START))


def stop_project():
    """停止当前工程计时并返回累计秒数（之后标签显示已停止的总时长）。"""
    global _PROJECT_BASE, _PROJECT_START, _PROJECT_VISIBLE
    total = project_elapsed_seconds()
    _PROJECT_BASE = total
    _PROJECT_START = None
    _PROJECT_VISIBLE = False
    return total


def project_timer_active():
    return _PROJECT_START is not None


def format_elapsed(seconds=None):
    sec = elapsed_seconds() if seconds is None else max(0, int(seconds))
    return "%02d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)


class WorkTimerLabel(QLabel):
    """右下角显示工作计时；颜色跟随主题，保证深浅底下都可读。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("workTimer")
        self.setToolTip("工作计时 = 本次软件运行时间；总计时 = 当前工程累计时间")
        self.setAlignment(Qt.AlignmentFlag.AlignRight
                          | Qt.AlignmentFlag.AlignVCenter)
        self._apply_style()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.refresh)

    def set_running(self, enabled):
        if enabled:
            self.refresh()
            self._timer.start()
        else:
            self._timer.stop()
        self.setVisible(enabled)

    def _apply_style(self):
        from . import theme
        p = theme.palette(theme.current())
        self.setStyleSheet(
            "QLabel#workTimer{color:%s;background:transparent;"
            "font-family:Consolas,'Microsoft YaHei',monospace;"
            "font-weight:600;padding:0 10px;}" % p["fg"])

    def refresh(self):
        total = format_elapsed(project_elapsed_seconds())
        if not _PROJECT_VISIBLE:
            total = "--:--:--"
        self.setText(i18n.trf("工作计时  {session}    总计时  {total}",
                             session=format_elapsed(), total=total))
        self._apply_style()

    def apply_ui_theme(self):
        self._apply_style()


def attach_to_statusbar(statusbar):
    """把计时控件固定到状态栏最右侧，返回控件。"""
    if statusbar is None:
        return None
    label = WorkTimerLabel(statusbar)
    statusbar.addPermanentWidget(label)
    return label
