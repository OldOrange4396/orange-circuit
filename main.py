"""OrangeCircuit —— 电气原理图设计软件入口。"""
import os
import sys

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from app import i18n
from app.logo import logo_icon
from app.main_window import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("OrangeCircuit")
    app.setOrganizationName("OrangeCircuit")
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

    argv = sys.argv[1:]
    demo = "--screenshot" in argv
    win = MainWindow(demo=demo)
    win.show()
    if i18n.lang() == i18n.LANG_EN:
        # 首屏即为英文（事件过滤器在 Show 时也会处理，这里显式调用更稳）
        i18n.apply_tree(win)

    if demo:
        # 自测模式：内存库填充示例数据后截图退出，不触碰任何用户文件
        out = argv[argv.index("--screenshot") + 1]
        win.demo_seed()

        def snap():
            win.grab().save(out)
            os._exit(0)   # 截图模式直接退出，避免 Qt 析构阶段的环境依赖

        QTimer.singleShot(900, snap)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
