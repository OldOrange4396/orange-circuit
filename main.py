"""OrangeCircuit —— 电气原理图设计软件入口。"""
import sys

from PySide6.QtCore import QEvent, QObject, QSettings, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QScrollArea

from app import i18n
from app.default_settings import apply_bundled_defaults
from app.file_assoc import extract_project_path_from_argv, register_windows_file_association
from app.logo import logo_icon
from app.main_window import MainWindow


class _SpinWheelGuard(QObject):
    """滚轮经过数值框时只滚动所属页面。"""

    def eventFilter(self, watched, event):
        if event.type() != QEvent.Type.Wheel or not isinstance(watched, QAbstractSpinBox):
            return False
        area = watched.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is not None:
            QApplication.sendEvent(area.viewport(), event)
        event.accept()
        return True


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("OrangeCircuit")
    app.setOrganizationName("OrangeCircuit")
    # A packaged defaults file applies only when this Windows user has no
    # existing OrangeCircuit settings. Upgrades never overwrite preferences.
    apply_bundled_defaults()
    wheel_guard = _SpinWheelGuard(app)
    app.installEventFilter(wheel_guard)
    app.setStyle("Fusion")
    app.setWindowIcon(logo_icon())
    # 界面语言：安装运行时翻译过滤器，并按已保存设置选择中文 / English
    i18n.install(app)
    i18n.set_lang(QSettings().value("ui/language", "zh"))
    # 启动时应用全局字体大小（越界/异常时回退默认 10 pt）
    try:
        font_size = int(QSettings().value("ui/font_size", 10))
    except (TypeError, ValueError):
        font_size = 10
    font_size = max(8, min(24, font_size))
    font = QFont(app.font())
    font.setPointSize(font_size)
    app.setFont(font)

    # 打包版首次/路径变动时自动写入当前用户 .ocdb 文件关联（双击/拖到图标打开）
    register_windows_file_association()
    initial_project = extract_project_path_from_argv(sys.argv)

    win = MainWindow()
    win.show()
    if i18n.lang() == i18n.LANG_EN:
        # 首屏即为英文（事件过滤器在 Show 时也会处理，这里显式调用更稳）
        i18n.apply_tree(win)

    if initial_project:
        QTimer.singleShot(0, lambda p=initial_project: win.open_project_path(p))

    # 启动 4 秒后安静检查更新：发现新版本才提示，断网/异常不打扰
    QTimer.singleShot(4000, win._startup_update_check)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
