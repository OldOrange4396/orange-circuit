"""全局主题配色（仅影响屏幕显示，不影响任何导出）。

三套主题：黑色、白色、灰色。
- UI 配色：由 QSS 模板按调色板生成，QApplication 全局应用；
- 画布配色：原理图 / 线束图 / 孔位图 / 柜内布局各自在重绘时读取，
  保证工具栏、侧边面板与画布同时换色；
- 导出：各导出入口会显式使用白纸黑线或独立的 PDF 绘制逻辑，不读取这里
  的纸面颜色，因此换主题不会改变 PDF / DXF / PNG / BOM 的工程图外观。
"""
import math
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSettings, QSize, Qt
from PySide6.QtGui import (QColor, QFont, QIcon, QIconEngine, QImage, QPainter, QPalette,
                           QPainterPath, QPen, QPicture, QPixmap, QRegion)
from PySide6.QtWidgets import QApplication, QToolButton, QVBoxLayout, QWidget

THEME_KEY = "ui/theme"
DEFAULT_THEME = "lightgray"
WIRE_LABEL_BLUE = "#1565c0"
_SLATE_BACKGROUND = "#454f61"
_SLATE_PAPER = "#212830"

THEMES = {
    "black": dict(
        label="黑色", dark=True,
        bg="#2b2b2b", panel="#2b2b2b", input="#1f1f1f", alt="#262626",
        fg="#e0e0e0", sub="#cfcfcf", border="#4a4a4a", border_strong="#6a6a6a",
        warning="#ffd08a", error="#ffb4b4", info="#a6d4ff", success="#a5e5b3",
        hover="#3a3d40", pressed="#333333", menu_hover="#4a4a4a",
        sel_bg="#455a64", sel_fg="#ffffff", accent="#ffb27a",
        header="#333333", header_fg="#dddddd", tab_sel="#383838",
        btn_bg="#3c3f41", btn_fg="#e8e8e8", btn_hover="#4a4d4f",
        disabled_bg="#333333", disabled_fg="#a5a5a5",
        tooltip_bg="#1f1f1f", tooltip_fg="#eeeeee",
        scroll="#5a5f63", scroll_hover="#6f7478", splitter="#3a3a3a",
        status_bg="#2b2b2b", status_fg="#cfcfcf",
        checked_bg="#4a2a2a", checked_border="#8d4a4a",
        gridline="#3a3a3a",
    ),
    "white": dict(
        label="白色", dark=False,
        bg="#ffffff", panel="#ffffff", input="#ffffff", alt="#f7f9fc",
        fg="#1f2a37", sub="#5b6675", border="#dfe5ee", border_strong="#b9c8dd",
        warning="#984006", error="#a62030", info="#175a94", success="#226c3a",
        hover="#f2f6fb", pressed="#eaf1fa", menu_hover="#fff1e8",
        sel_bg="#e8f0fb", sel_fg="#123a66", accent="#b24610",
        header="#f6f8fc", header_fg="#5b6675", tab_sel="#ffffff",
        btn_bg="#ffffff", btn_fg="#1f2a37", btn_hover="#f4f8fd",
        disabled_bg="#f5f7fa", disabled_fg="#a7b1bf",
        tooltip_bg="#1f2a37", tooltip_fg="#f7f9fc",
        scroll="#c9d3e0", scroll_hover="#aebcd0", splitter="#e6eaf1",
        status_bg="#ffffff", status_fg="#4b5866",
        checked_bg="#fff0e6", checked_border="#f4c3a1",
        gridline="#edf1f6",
    ),
    "lightgray": dict(
        label="灰色", dark=True,
        bg=_SLATE_BACKGROUND, panel=_SLATE_BACKGROUND, input="#303947", alt="#374252",
        fg="#f7f9fc", sub="#d0d8e4", border="#667388", border_strong="#8794a8",
        warning="#ffd08a", error="#ffb4b4", info="#a6d4ff", success="#a5e5b3",
        hover="#566378", pressed="#384354", menu_hover="#566378",
        sel_bg="#52667e", sel_fg="#ffffff", accent="#ffb27a",
        header="#3b4556", header_fg="#e0e7f1", tab_sel="#526178",
        btn_bg="#3b4556", btn_fg="#f7f9fc", btn_hover="#566378",
        disabled_bg="#394455", disabled_fg="#b3bfd0",
        tooltip_bg=_SLATE_PAPER, tooltip_fg="#f7f9fc",
        scroll="#718098", scroll_hover="#8a99b0", splitter="#3b4556",
        status_bg=_SLATE_BACKGROUND, status_fg="#d0d8e4",
        checked_bg="#605466", checked_border="#a1889d",
        gridline="#59677b",
    ),

}

ALIASES = {"dark": "black", "light": "white", "blueprint": "lightgray", "orange": "white", "beige": "white", "": "white"}

CANVAS = {
    "black": dict(
        dark=True, workspace="#171d25", paper="#000000",
        grid_minor=(255, 255, 255, 26), grid_major=(255, 255, 255, 54),
        shadow=(0, 0, 0, 90), board_paper="#f7f8fa", board_grid="#dfe3e8",
        board_edge="#e04b1a",
    ),
    "white": dict(
        dark=False, workspace="#e7ecf3", paper="#ffffff",
        grid_minor=(0, 0, 0, 16), grid_major=(0, 0, 0, 38),
        shadow=(10, 20, 35, 30), board_paper="#ffffff", board_grid="#e1e6ec",
        board_edge="#e04b1a",
    ),
    "lightgray": dict(
        dark=True, workspace=_SLATE_BACKGROUND, paper=_SLATE_PAPER,
        grid_minor=(48, 55, 70, 85), grid_major=(48, 55, 70, 255),
        shadow=(10, 20, 35, 70), board_paper="#ffffff", board_grid="#e3e7ec",
        board_edge="#e04b1a",
    ),

}

ORDER = ["black", "white", "lightgray"]

_CURRENT_KEY = None


def current():
    """当前主题（内存缓存）：画布每帧重绘都读这里，避免反复读 QSettings。"""
    global _CURRENT_KEY
    if _CURRENT_KEY is None:
        _CURRENT_KEY = load_key()
    return _CURRENT_KEY


def normalize(key):
    """把旧配置 dark/light 或空值归一化为新主题 key。"""
    k = str(key or "").strip().lower()
    k = ALIASES.get(k, k)
    return k if k in THEMES else "white"


def load_key():
    return normalize(QSettings().value(THEME_KEY, DEFAULT_THEME))


def save_key(key):
    global _CURRENT_KEY
    key = normalize(key)
    _CURRENT_KEY = key
    QSettings().setValue(THEME_KEY, key)


def is_dark(key):
    return bool(THEMES[normalize(key)]["dark"])


def label(key):
    return THEMES[normalize(key)]["label"]


def status_red():
    """屏幕上未放置或告警文字的红色。"""
    return palette(current())["error"] if is_dark(current()) else "#c62828"


def palette(key):
    return THEMES[normalize(key)]


def set_text_tone(widget, tone):
    if widget.property("textTone") != tone:
        widget.setProperty("textTone", tone)
        repolish(widget)


_paper_brightness = None


def paper_brightness():
    global _paper_brightness
    if _paper_brightness is None:
        try:
            value = int(QSettings().value("ui/paper_brightness", 100))
        except (TypeError, ValueError):
            value = 100
        _paper_brightness = max(0, min(100, value))
    return _paper_brightness


def set_paper_brightness(value):
    global _paper_brightness
    _paper_brightness = max(0, min(100, int(value)))
    QSettings().setValue("ui/paper_brightness", _paper_brightness)


def canvas(key):
    colors = CANVAS[normalize(key)]
    percent = paper_brightness()
    if percent == 100:
        return colors
    adjusted = dict(colors)
    for role in ("paper", "board_paper", "board_grid"):
        color = QColor(colors[role])
        adjusted[role] = QColor(*(round(c * percent / 100)
                                  for c in (color.red(), color.green(), color.blue()))).name()
    return adjusted


def monochrome_ink(color, inverted):
    """反转黑白及严格灰阶，保留彩色与透明度。"""
    ink = QColor(color)
    if inverted and ink.isValid() and ink.red() == ink.green() == ink.blue():
        level = 255 - ink.red()
        ink.setRgb(level, level, level, ink.alpha())
    return ink


_QSS_TEMPLATE = """
QWidget {{ background: {bg}; color: {fg}; }}
QMainWindow, QDialog {{ background: {bg}; }}
QMenuBar {{ background: {panel}; color: {fg}; padding: 2px; }}
QMenuBar::item {{ padding: 4px 10px; border-radius: 4px; }}
QMenuBar::item:selected {{ background: {menu_hover}; }}
QMenuBar#schematicMenuBar {{ padding: 3px 2px 0; }}
QMenuBar#schematicMenuBar::item {{ padding: 2px 10px; }}
QMenu {{ background: {panel}; color: {fg}; border: 1px solid {border}; padding: 4px; }}
QMenu::item {{ padding: 5px 22px 5px 14px; border-radius: 4px; }}
/* 勾选栏使用与普通菜单相同的左侧留白，保持文字起点一致。 */
QMenu[menuIndicatorInPadding="true"]::item {{ padding-left: 0px; }}
QMenu[menuIndicatorInPadding="true"]::indicator {{ width: 14px; }}
QMenu::item:selected {{ background: {menu_hover}; color: {accent}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 8px; }}
QToolBar {{ background: {panel}; border: none; spacing: 4px; padding: 3px 6px; }}
QToolBar#main_toolbar, QToolBar#main_toolbar_2, QToolBar#wire_toolbar,
QToolBar#schematic_export_toolbar {{ spacing: 2px; padding: 1px 4px; }}
QWidget#drawingToolbar {{ background: {bg}; }}
QWidget#drawingToolbar QLabel, QWidget#schematicToolbarSpacer {{ background: transparent; }}
QFrame#previewBox {{ background: {panel}; border: 1px solid {border_strong}; border-radius: 4px; }}
QFrame#previewHeader {{ background: {header}; border: none; }}
QFrame#previewHeader QLabel {{ background: transparent; color: {header_fg}; font-size: 11px; }}
QWidget#previewGrip, QWidget#cabinetAxialControls {{ background: transparent; }}
QWidget#cabinetAxialControls QPushButton {{
    background: {btn_bg}; color: {btn_fg}; border: 1px solid {border_strong};
    border-radius: 3px; padding: 0;
}}
QWidget#cabinetAxialControls QPushButton:hover {{ background: {btn_hover}; }}
QWidget#propPanel {{ background: {panel}; }}
QWidget#propPanel QLabel {{ background: transparent; }}
QToolBar#mainToolbarSeparator {{ background: {border_strong}; border: none; margin: 0; padding: 0; }}
QToolBar::separator {{ background: {border}; width: 1px; margin: 4px 6px; }}
QToolBar#main_toolbar::separator, QToolBar#main_toolbar_2::separator {{ margin: 4px 3px; }}
QToolButton {{ border: 1px solid transparent; border-radius: 6px; padding: 2px; }}
QToolButton:hover {{ background: {hover}; border-color: {border}; }}
QToolButton:pressed {{ background: {pressed}; }}
QToolButton:checked {{ background: {checked_bg}; border-color: {checked_border}; }}
QToolTip {{ background: {tooltip_bg}; color: {tooltip_fg}; border: 1px solid {border};
           padding: 4px 6px; border-radius: 4px; }}
QStatusBar {{ background: {status_bg}; color: {status_fg}; border-top: 1px solid {border}; }}
QStatusBar::item {{ border: none; }}
QDockWidget {{ color: {fg}; }}
QDockWidget::title {{ background: {panel}; padding: 6px; border-bottom: 1px solid {border}; }}
QTreeWidget, QFrame#schematicThumbnail, QFrame#schematicPartsPanel,
QListWidget, QPlainTextEdit, QLineEdit, QComboBox,
QSpinBox, QDoubleSpinBox, QKeySequenceEdit {{
    background: {input}; color: {fg}; border: 1px solid {border}; border-radius: 6px;
    alternate-background-color: {alt};
    selection-background-color: {sel_bg}; selection-color: {sel_fg};
}}
QFrame#schematicPartsPanel, QWidget#schematicPartsControls, QWidget#calledDevicePane,
QSplitter[librarySidebarPage="true"], QTreeWidget[sidebarTree="true"] {{
    background: {input}; border: none;
}}
QWidget#schematicPartsDivider {{ background: {gridline}; }}
QLabel[sidebarHeading="true"] {{
    background: transparent; color: {sub}; font-weight: normal;
}}
QWidget#calledDeviceHeader {{ background: transparent; border-bottom: 1px solid {gridline}; }}
QSplitter[librarySidebarPage="true"] {{
    border: 1px solid {gridline}; border-radius: 7px;
}}
QSplitter#calledDeviceSplit::handle:vertical {{
    border: none; margin: 0 8px;
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
        stop: 0 transparent, stop: 0.40 transparent, stop: 0.401 {border_strong},
        stop: 0.599 {border_strong}, stop: 0.60 transparent, stop: 1 transparent);
}}
QSplitter#calledDeviceSplit::handle:vertical:hover,
QSplitter#calledDeviceSplit::handle:vertical:pressed {{
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
        stop: 0 transparent, stop: 0.34 transparent, stop: 0.341 {accent},
        stop: 0.659 {accent}, stop: 0.66 transparent, stop: 1 transparent);
}}
QHeaderView#schematicPartsHeader {{ background: {header}; border: none; }}
QWidget#deviceLibraryHeading {{ background: {bg}; border: none; }}
QLineEdit[compactSidebar="true"] {{ padding: 1px 4px; }}
QComboBox[compactSidebar="true"] {{ padding: 1px 16px 1px 5px; }}
QTabWidget[compactSidebar="true"] QTabBar::tab {{ padding: 3px 6px; }}
QTreeWidget#schematicPartsTree::item {{ border-radius: 0; }}
/* Match the viewport to the rows so fractional scaling cannot expose the panel behind them. */
QWidget#branchTreeViewport, QTreeWidget > QWidget, QListWidget > QWidget {{ background: {input}; }}
QSpinBox:disabled, QDoubleSpinBox:disabled {{
    color: {disabled_fg}; background: {disabled_bg}; border-color: {border};
}}
QComboBox {{ padding: 2px 16px 2px 6px; }}
QWidget[wireParameterFields="true"] QLineEdit {{ padding: 2px 6px; }}
QWidget[wireParameterFields="true"] QComboBox QLineEdit {{ padding: 0; border: none; }}
QWidget[wireParameterFields="true"] QComboBox:!editable {{ padding-left: 8px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: top right;
                       width: 12px; margin: 4px 1px; border-left: 1px solid {border}; }}
QComboBox::down-arrow, QToolButton::menu-arrow {{ image: url("{dropdown_arrow}");
                                                  width: 6px; height: 6px; }}
QToolButton::menu-button {{ width: 12px; border: none; margin: 5px 0;
                            border-left: 1px solid {border}; }}
QTreeWidget::item, QListWidget::item {{ padding: 3px 2px; border: none; border-radius: 0px; }}
QTreeWidget::item:selected, QListWidget::item:selected {{
    background: {sel_bg}; color: {sel_fg};
}}
QTreeWidget::item:hover, QListWidget::item:hover {{ background: {hover}; }}
QListWidget#symbolPinBookmarks {{ border-radius: 4px; }}
QListWidget#symbolPinBookmarks::item {{ padding: 0 6px; border-bottom: 1px solid {gridline};
                                      border-left: 3px solid transparent; }}
QListWidget#symbolPinBookmarks::item:selected {{ border-left: 3px solid #d32f2f; }}
QHeaderView::section {{ background: {header}; color: {header_fg}; border: none;
                       border-bottom: 1px solid {border}; padding: 6px 8px; }}
QHeaderView#schematicPartsHeader::section {{
    background: {header}; color: {header_fg}; border: none; padding: 3px 6px;
}}
QTableWidget {{ background: {input}; alternate-background-color: {alt}; color: {fg};
               border: 1px solid {border}; border-radius: 6px;
               gridline-color: {gridline}; selection-background-color: {sel_bg};
               selection-color: {sel_fg}; }}
QTableWidget::item {{ padding: 4px 6px; }}
QTableWidget::item:selected {{ background: {sel_bg}; color: {sel_fg}; }}
QTabWidget::pane {{ border: 1px solid {border}; border-radius: 8px; background: {panel}; }}
QTabWidget#deviceLibrarySidebar::pane {{
    background: {input}; border: none; border-radius: 6px; top: 2px;
}}
QTabWidget#deviceLibrarySidebar QTabBar::tab:selected {{
    background: {input}; color: {accent}; border-color: transparent;
}}
QTabWidget#schematicNavigation::pane {{
    background: {input}; border: 1px solid {gridline}; border-radius: 6px;
}}
QTabWidget#schematicNavigation QTabBar::tab:selected {{
    background: {input}; color: {accent}; border-color: {gridline};
}}
QTreeWidget#schematicPageTree {{ border: none; }}
QTabWidget#harnessPartsTabs::pane {{ border: none; background: transparent; }}
QTabWidget#drawingLanguageTabs::pane {{ border: none; background: transparent; }}
QTabWidget#drawingLanguageTabs QTabBar::tab:selected {{ border: none; }}
QTableWidget#drawingLanguageTable {{ border: none; }}
QTableWidget#drawingLanguageTable QHeaderView::section {{ border-right: 1px solid {gridline}; }}
QTableWidget#drawingLanguageTable QHeaderView::section:last,
QTableWidget#drawingLanguageTable QHeaderView::section:only-one {{ border-right: none; }}
QTabBar::tab {{ background: transparent; color: {sub}; padding: 6px 8px;
               margin-right: 2px; border: 1px solid transparent; border-radius: 6px; }}
QTabBar::tear {{ width: 0px; border: none; image: none; }}
QTabBar::tab:selected {{ background: {tab_sel}; color: {accent}; border: 1px solid {border}; }}
QTabBar#symbolConnectorTabs::tab {{ background: {header}; border: 1px solid {border}; }}
QTabBar#symbolConnectorTabs::tab:selected {{ background: {input}; color: {accent}; }}
QPushButton {{ background: {btn_bg}; color: {btn_fg}; border: 1px solid {border};
              border-radius: 6px; padding: 5px 14px; }}
QPushButton:hover {{ background: {btn_hover}; border-color: {border_strong}; }}
QPushButton:pressed {{ background: {pressed}; }}
QPushButton:disabled {{ color: {disabled_fg}; background: {disabled_bg}; border-color: {border}; }}
{drawing_generate}
QPushButton[accountAction="login"]:enabled {{
    background: #135da7; color: #ffffff; border: 1px solid #78b7ed; font-weight: 700;
}}
QPushButton[accountAction="logout"]:enabled {{
    background: #a3283a; color: #ffffff; border: 1px solid #f4a0a9; font-weight: 700;
}}
QPushButton[accountAction="login"]:hover {{ background: #0c4c90; }}
QPushButton[accountAction="logout"]:hover {{ background: #8a1e31; }}
QPushButton[accountAction]:focus {{ border: 2px solid {accent}; padding: 4px 13px; }}
QGroupBox {{ color: {fg}; border: 1px solid {border}; border-radius: 8px;
            margin-top: 10px; padding-top: 10px; background: {panel}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; }}
QCheckBox, QRadioButton {{ color: {fg}; spacing: 6px; }}
QLabel {{ color: {fg}; }}
QLabel:disabled {{ color: {disabled_fg}; }}
QLabel[muted="true"] {{ color: {sub}; }}
QWidget[textTone="warning"] {{ color: {warning}; }}
QWidget[textTone="error"] {{ color: {error}; }}
QWidget[textTone="info"] {{ color: {info}; }}
QWidget[textTone="success"] {{ color: {success}; }}
QWidget[textTone="sub"] {{ color: {sub}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {scroll}; min-height: 30px; border-radius: 5px; }}
QScrollBar::handle:vertical:hover {{ background: {scroll_hover}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {scroll}; min-width: 30px; border-radius: 5px; }}
QScrollBar::handle:horizontal:hover {{ background: {scroll_hover}; }}
QTreeWidget[sidebarTree="true"] QScrollBar,
QTreeWidget[sidebarTree="true"] QScrollBar::groove {{
    background: {input}; border: none;
}}
QSplitter::handle {{ background: {splitter}; }}
QSplitter::handle:horizontal {{ width: 4px; }}
QSplitter::handle:vertical {{ height: 4px; }}
QSplitter#harnessLeftSplitter::handle:vertical {{
    height: 9px;
    background: qlineargradient(x1: 0, y1: 0, x2: 0, y2: 1,
        stop: 0 transparent, stop: 0.44 transparent, stop: 0.441 {border_strong},
        stop: 0.559 {border_strong}, stop: 0.56 transparent, stop: 1 transparent);
}}
QSplitter[schematicGrip="true"]::handle,
QMainWindow[schematicGrips="true"]::separator {{
    background: transparent; border: none;
}}
QMainWindow[schematicGrips="true"]::separator {{ width: 7px; height: 7px; }}
"""


def qss(key):
    arrow = "dropdown_light.svg" if is_dark(key) else "dropdown_dark.svg"
    asset = Path(__file__).resolve().parent / "assets" / arrow
    return _QSS_TEMPLATE.format(
        dropdown_arrow=asset.as_posix(),
        drawing_generate=drawing_action_qss(
            'QPushButton[drawingActionTone="generate"]', "generate", key),
        **palette(key),
    )


def drawing_toolbar(*rows):
    """给绘图窗口的操作行提供连续的工具栏背景。"""
    toolbar = QWidget()
    toolbar.setObjectName("drawingToolbar")
    layout = QVBoxLayout(toolbar)
    layout.setContentsMargins(0, 0, 0, 0)
    for row in rows:
        layout.addLayout(row)
    return toolbar


def border_qss(key=None):
    """孔位图等窗口内局部按钮的统一描边样式（跟随主题）。"""
    p = palette(key or current())
    return ("QToolButton{background:%s;color:%s;border:1px solid %s;"
            "border-radius:3px;padding:2px 6px;}"
            "QToolButton:hover{background:%s;}"
            "QToolButton:checked{background:%s;border-color:%s;}"
            "QToolButton:disabled{color:%s;}"
            % (p["btn_bg"], p["fg"], p["border_strong"], p["hover"],
               p["checked_bg"], p["checked_border"], p["disabled_fg"]))


def drawing_action_color(tone, key=None):
    light, dark = {
        "generate": ("#236838", "#9cdda9"),
        "close": ("#215c9f", "#93c5ff"),
    }[tone]
    return dark if is_dark(key or current()) else light


def drawing_action_qss(selector, tone, key=None):
    return f"{selector}:enabled{{color:{drawing_action_color(tone, key)};}}"


def _mix(c1, c2, t):
    c1, c2 = QColor(c1), QColor(c2)
    t = max(0.0, min(1.0, float(t)))
    return QColor(int(c1.red() * t + c2.red() * (1 - t)),
                  int(c1.green() * t + c2.green() * (1 - t)),
                  int(c1.blue() * t + c2.blue() * (1 - t)))


def icon_fg():
    """当前主题下图标的主前景色（深色主题为亮色，浅色主题为深色）。"""
    return palette(current())["fg"]


def icon_color(base="#37474f"):
    """图标颜色：深色主题统一切到亮色前景，浅色主题保持原有深色。

    深色主题前景色与面板底的对比度均 >= 4.5:1（见 palette 的 fg/panel）。
    """
    return icon_fg() if is_dark(current()) else base


def icon_accent(light, dark=None):
    """彩色图标（电缆蓝、查找绿等）：深色主题换用更亮的同色系。"""
    if is_dark(current()):
        if dark:
            return dark
        return QColor(light).lighter(155).name()
    return light


def cross_icon_accent():
    return icon_accent("#b86408", "#ffc171")


def tool_icon_color(active=False):
    """操作图标用中性灰；选中按钮的浅色底使用深灰。"""
    return "#e0e0e0" if is_dark(current()) and not active else "#404040"


TOOL_BUTTON_ARROW_WIDTH = 12


def paint_short_separator(painter, x, top, height, *, active=False):
    color = "#ef9a9a" if active else palette(current())["border"]
    if height > 10:
        painter.save()
        painter.setPen(QPen(QColor(color), 1))
        painter.drawLine(x, top + 5, x, top + height - 6)
        painter.restore()


def paint_tool_button_arrow(painter, widget, active=False):
    colors = palette(current())
    arrow = tool_icon_color(active) if widget.isEnabled() else colors["disabled_fg"]
    x = widget.width() - TOOL_BUTTON_ARROW_WIDTH
    cy = widget.height() / 2
    paint_short_separator(painter, x, 0, widget.height(), active=active)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(arrow))
    triangle = QPainterPath()
    cx = x + TOOL_BUTTON_ARROW_WIDTH / 2
    triangle.moveTo(cx - 2.1, cy - 2.0)
    triangle.lineTo(cx + 2.1, cy - 2.0)
    triangle.quadTo(cx + 2.9, cy - 2.0, cx + 2.4, cy - 1.3)
    triangle.lineTo(cx + 0.5, cy + 2.1)
    triangle.quadTo(cx, cy + 2.9, cx - 0.5, cy + 2.1)
    triangle.lineTo(cx - 2.4, cy - 1.3)
    triangle.quadTo(cx - 2.9, cy - 2.0, cx - 2.1, cy - 2.0)
    triangle.closeSubpath()
    painter.drawPath(triangle)
    painter.restore()


TOOL_ICON_SIZE = 20
_TOOL_GLYPH_SCALE = 0.70
TOOL_STROKE_WIDTH = 1.4
SECONDARY_TOOL_STROKE = 1.15
TOOL_BUTTON_WIDTH = 32
TOOL_BUTTON_HEIGHT = 28


def wire_tool_color():
    return icon_accent("#488a5a", "#81c784")


def style_toolbar_button(button, *, active=False, split=False):
    """统一绘图工具按钮；带文字和下拉区的按钮可保留额外宽度。"""
    key = current()
    dark = is_dark(key)
    colors = palette(key)
    if active:
        bg, border, hover = "#ffcdd2", "#e57373", "#ffd9dc"
    elif key == "lightgray":
        bg, border, hover = colors["btn_bg"], colors["border"], colors["btn_hover"]
    elif dark:
        bg, border, hover = "#3c3f41", "#555555", "#4a4d4f"
    else:
        bg, border, hover = "#eef1f5", "#dbe4f0", "#e2ecf8"
    checked_bg, checked_border = ("#4b3138", "#a76974") if dark and not active else (
        "#ffcdd2", "#e57373")
    if key == "lightgray" and not active:
        checked_bg, checked_border = colors["checked_bg"], colors["checked_border"]
    text_beside = button.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonTextBesideIcon
    icon_only = not text_beside and (not button.icon().isNull() or not button.text())
    split = split or button.popupMode() == QToolButton.ToolButtonPopupMode.MenuButtonPopup
    button.setIconSize(QSize(TOOL_ICON_SIZE, TOOL_ICON_SIZE))
    arrow_w = getattr(button, "ARROW_W", TOOL_BUTTON_ARROW_WIDTH)
    if split:
        button.setFixedSize(TOOL_BUTTON_WIDTH + arrow_w, TOOL_BUTTON_HEIGHT)
    elif icon_only:
        button.setFixedSize(TOOL_BUTTON_WIDTH, TOOL_BUTTON_HEIGHT)
    else:
        button.setFixedHeight(TOOL_BUTTON_HEIGHT)
    button.setAutoRaise(False)
    button.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
    if split and not text_beside:
        padding = f"0 {arrow_w}px 0 0"
    elif text_beside or not (icon_only or split):
        padding = "0 5px"
    else:
        padding = "0"
    foreground = "color:#303947;" if key == "lightgray" and active else ""
    css = (
        f"QToolButton{{padding:{padding};border:1px solid {border};border-radius:6px;"
        f"background:{bg};{foreground}}}QToolButton:hover{{background:{hover};}}"
        f"QToolButton:checked{{background:{checked_bg};border-color:{checked_border};}}"
        "QToolButton::menu-indicator{image:none;}")
    if split:
        css += (
            f"QToolButton::menu-button{{subcontrol-origin:border;subcontrol-position:top right;"
            f"width:{arrow_w}px;border:none;border-top-right-radius:6px;border-bottom-right-radius:6px;}}"
        )
    if tone := button.property("drawingActionTone"):
        css += drawing_action_qss("QToolButton", tone)
    button.setStyleSheet(css)


def style_export_button(button):
    """导出区共用外框，按钮内部只绘制文字。"""
    button.setFixedHeight(TOOL_BUTTON_HEIGHT)
    button.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
    hover = icon_accent("#e65100", "#ffab70")
    button.setStyleSheet(
        "QToolButton{padding:0 5px;background:transparent;border:0;}"
        "QToolButton:hover,QToolButton:pressed{background:transparent;border:0;}"
        f"QToolButton:enabled:hover{{color:{hover};}}")


def icon_fill(color):
    fill = QColor(color)
    fill.setAlpha(53 if is_dark(current()) else 34)
    return fill


def icon_pixmap(width, height=None, *, dpr=2):
    """按指定像素密度创建透明画布，画笔继续使用逻辑尺寸。"""
    pixmap = QPixmap(round(width * dpr), round((width if height is None else height) * dpr))
    pixmap.setDevicePixelRatio(dpr)
    pixmap.fill(Qt.GlobalColor.transparent)
    return pixmap


def icon_disabled():
    """禁用色：取前景色 62% + 背景色，保持可见但明显弱于正常态。"""
    p = palette(current())
    return _mix(p["fg"], p["bg"], 0.62).name()


def _disabled_pixmap(pm):
    image = pm.toImage().convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    ratio = image.devicePixelRatio()
    color = QColor(icon_disabled())
    color.setAlpha(219)
    painter = QPainter(image)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(QRectF(0, 0, image.width() / ratio, image.height() / ratio), color)
    painter.end()
    return QPixmap.fromImage(image)


def icon_from_pixmap(pm):
    """为图标提供显式禁用态，避免深色底下禁用图标消失。"""
    icon = QIcon()
    icon.addPixmap(pm, QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(_disabled_pixmap(pm), QIcon.Mode.Disabled, QIcon.State.Off)
    return icon


class ToolbarIconPainter(QPainter):
    """Record a glyph with one stroke width, irrespective of its local scale."""

    def __init__(self, picture, stroke):
        super().__init__(picture)
        self.stroke = stroke

    def setPen(self, pen):
        if isinstance(pen, QPen) and pen.style() != Qt.PenStyle.NoPen:
            pen = QPen(pen)
            transform = self.worldTransform()
            scale = math.hypot(transform.m11(), transform.m12())
            pen.setWidthF(self.stroke / scale)
        super().setPen(pen)


def _tool_picture_bounds(picture, size):
    ratio = 8
    padding = 4
    probe = icon_pixmap(size + 2 * padding, dpr=ratio)
    painter = QPainter(probe)
    painter.drawPicture(padding, padding, picture)
    painter.end()
    bounds = QRegion(probe.mask()).boundingRect()
    return QRectF(bounds.x() / ratio - padding, bounds.y() / ratio - padding,
                  bounds.width() / ratio, bounds.height() / ratio)


class _VectorToolIconEngine(QIconEngine):
    """Paint the picture at the exact size and device scale requested by Qt."""

    def __init__(self, picture, bounds, glyph_scale):
        super().__init__()
        self.picture = picture
        self.bounds = bounds
        self.glyph_scale = glyph_scale
        self._images = {}

    def clone(self):
        return _VectorToolIconEngine(self.picture, self.bounds, self.glyph_scale)

    def _draw(self, painter, rect):
        extent = max(self.bounds.width(), self.bounds.height())
        scale = min(rect.width(), rect.height()) * self.glyph_scale / extent
        painter.save()
        painter.translate(rect.center())
        painter.scale(scale, scale)
        painter.translate(-self.bounds.center())
        painter.drawPicture(0, 0, self.picture)
        painter.restore()

    def paint(self, painter, rect, mode, state):
        if mode == QIcon.Mode.Disabled:
            ratio = painter.device().devicePixelRatioF()
            painter.drawPixmap(rect.topLeft(), self.scaledPixmap(rect.size(), mode, state, ratio))
        else:
            self._draw(painter, QRectF(rect))

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        key = (size.width(), size.height(), mode, scale)
        if key not in self._images:
            canvas = icon_pixmap(size.width(), size.height(), dpr=scale)
            painter = QPainter(canvas)
            rect = QRectF(0, 0, canvas.width() / scale, canvas.height() / scale)
            self._draw(painter, rect)
            painter.end()
            self._images[key] = _disabled_pixmap(canvas) if mode == QIcon.Mode.Disabled else canvas
        return self._images[key]


def vector_tool_icon(build, size=TOOL_ICON_SIZE, *,
                     glyph_scale=_TOOL_GLYPH_SCALE, stroke_width=TOOL_STROKE_WIDTH):
    """Fit the vector geometry while retaining the shared final stroke width."""
    stroke = stroke_width * size / TOOL_ICON_SIZE
    picture = build(stroke)
    for _ in range(2):
        bounds = _tool_picture_bounds(picture, size)
        if bounds.isEmpty():
            return QIcon()
        extent = max(bounds.width(), bounds.height())
        picture = build(stroke * extent / (size * glyph_scale))
    return QIcon(_VectorToolIconEngine(picture, _tool_picture_bounds(picture, size), glyph_scale))


def cabinet_name_font():
    """Keep cabinet headings bold while inheriting the application's UI font."""
    font = QFont()
    font.setBold(True)
    return font


def gallery_icon(size=20, *, stroke_width=TOOL_STROKE_WIDTH):
    """统一的图库导入图标：图片轮廓直接接到文件夹上沿。"""
    def build(stroke):
        drawing = QPicture()
        p = ToolbarIconPainter(drawing, stroke)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(size / 18.0, size / 18.0)
        pen = QPen(QColor(tool_icon_color()), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        picture = QPainterPath(QPointF(8.5, 7.0))
        for x, y in ((8.5, 1.5), (15.5, 1.5), (15.5, 7.0)):
            picture.lineTo(x, y)
        p.drawPath(picture)
        folder = QPainterPath(QPointF(2.5, 5.0))
        for x, y in ((7, 5), (8.5, 7), (15.5, 7), (15.5, 14), (2.5, 14)):
            folder.lineTo(x, y)
        folder.closeSubpath()
        p.drawPath(folder)
        p.end()
        return drawing

    return vector_tool_icon(build, size, stroke_width=stroke_width)


def folder_icon(size=16, *, color=None):
    """主题感知的文件夹图标（替换标准图标，保证深色底下可见）。"""
    pm = icon_pixmap(size)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color or icon_color()), 1.4)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(_mix(color or icon_fg(), palette(current())["panel"], 0.22))
    s = float(size)
    path = QPainterPath(QPointF(s * 0.13, s * 0.32))
    path.lineTo(s * 0.40, s * 0.32)
    path.lineTo(s * 0.48, s * 0.42)
    path.lineTo(s * 0.87, s * 0.42)
    path.lineTo(s * 0.87, s * 0.79)
    path.lineTo(s * 0.13, s * 0.79)
    path.closeSubpath()
    p.drawPath(path)
    p.end()
    return icon_from_pixmap(pm)


def file_icon(size=22):
    """主题感知的工程文件图标（替代标准文件图标）。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(tool_icon_color()), 1.5)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    s = float(size)
    path = QPainterPath(QPointF(s * 0.26, s * 0.12))
    path.lineTo(s * 0.62, s * 0.12)
    path.lineTo(s * 0.76, s * 0.28)
    path.lineTo(s * 0.76, s * 0.88)
    path.lineTo(s * 0.26, s * 0.88)
    path.closeSubpath()
    p.drawPath(path)
    p.drawLine(QPointF(s * 0.62, s * 0.12), QPointF(s * 0.62, s * 0.28))
    p.drawLine(QPointF(s * 0.62, s * 0.28), QPointF(s * 0.76, s * 0.28))
    p.drawLine(QPointF(s * 0.34, s * 0.48), QPointF(s * 0.68, s * 0.48))
    p.drawLine(QPointF(s * 0.34, s * 0.60), QPointF(s * 0.68, s * 0.60))
    p.drawLine(QPointF(s * 0.34, s * 0.72), QPointF(s * 0.56, s * 0.72))
    p.end()
    return icon_from_pixmap(pm)


def repolish(widget):
    """强制控件按新 QSS 立即重绘（unpolish/polish + update），避免滞后一帧。"""
    if widget is None:
        return
    try:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()
        if widget.isVisible():
            # 同步重绘，保证与画布/工具栏同一帧换色，不滞后一拍
            widget.repaint()
    except (RuntimeError, AttributeError):
        pass


def repolish_all(root):
    """主题切换时对整棵控件树执行样式往返，左侧标签等立即跟随。"""
    if root is None:
        return
    repolish(root)
    try:
        for w in root.findChildren(QWidget):
            repolish(w)
    except RuntimeError:
        pass


class _WindowsCaptionTheme(QObject):
    """将应用调色板同步到 Windows 原生标题栏。"""

    def __init__(self, app):
        super().__init__(app)
        import ctypes
        from ctypes import wintypes

        self._set_attribute = ctypes.WinDLL("dwmapi").DwmSetWindowAttribute
        self._set_attribute.argtypes = (wintypes.HWND, wintypes.DWORD,
                                         ctypes.c_void_p, wintypes.DWORD)
        self._set_attribute.restype = ctypes.c_long
        self._ctypes = ctypes
        self._wintypes = wintypes

    def eventFilter(self, widget, event):
        if (event.type() in (QEvent.Type.Show, QEvent.Type.WindowActivate,
                             QEvent.Type.WindowDeactivate)
                and isinstance(widget, QWidget)):
            self.apply(widget, current())
        return False

    def apply(self, widget, key):
        if (not widget.isWindow()
                or widget.windowType() in (Qt.WindowType.Popup, Qt.WindowType.ToolTip)
                or widget.windowFlags() & Qt.WindowType.FramelessWindowHint):
            return
        handle = widget.windowHandle()
        if handle is None:
            return
        hwnd = int(handle.winId())
        if not hwnd:
            return

        def set_attribute(attribute, value):
            return self._set_attribute(hwnd, attribute, self._ctypes.byref(value),
                                       self._ctypes.sizeof(value))

        def colorref(name):
            color = QColor(name)
            return self._wintypes.DWORD(color.red() | color.green() << 8 | color.blue() << 16)

        colors = palette(key)
        dark = is_dark(key)
        # Windows 11 支持显式标题栏配色，可独立于系统的深浅主题。
        set_attribute(20, self._wintypes.BOOL(dark))  # DWMWA_USE_IMMERSIVE_DARK_MODE
        border = colors["border_strong" if widget.isActiveWindow() else "border"]
        set_attribute(34, colorref(border) if dark else self._wintypes.DWORD(0xFFFFFFFF))
        if set_attribute(35, colorref(colors["header"])) == 0:  # DWMWA_CAPTION_COLOR
            set_attribute(36, colorref(colors["header_fg"]))   # DWMWA_TEXT_COLOR
        elif key == DEFAULT_THEME:
            set_attribute(20, self._wintypes.BOOL(False))


def apply_app(key):
    """应用全局 QSS（所有顶层窗口、对话框一并生效）。"""
    global _CURRENT_KEY
    key = normalize(key)
    _CURRENT_KEY = key
    app = QApplication.instance()
    if app is not None:
        colors = palette(key)
        app_palette = app.palette()
        for role, tone in ((QPalette.ColorRole.Mid, "sub"),
                           (QPalette.ColorRole.PlaceholderText, "sub"),
                           (QPalette.ColorRole.Link, "info")):
            app_palette.setColor(role, QColor(colors[tone]))
        app.setPalette(app_palette)
        app.setStyleSheet(qss(key))
        if sys.platform == "win32" and app.platformName() == "windows":
            caption_theme = getattr(app, "_caption_theme", None)
            if caption_theme is None:
                try:
                    caption_theme = _WindowsCaptionTheme(app)
                except (AttributeError, OSError):
                    return
                app._caption_theme = caption_theme
                app.installEventFilter(caption_theme)
            for widget in app.topLevelWidgets():
                caption_theme.apply(widget, key)


def refresh_open_windows(key=None):
    """通知已打开的独立窗口按新主题刷新局部样式与画布。"""
    key = normalize(key or load_key())
    app = QApplication.instance()
    if app is None:
        return
    for w in app.topLevelWidgets():
        try:
            if not w.isVisible():
                continue
        except RuntimeError:
            continue
        fn = getattr(w, "apply_ui_theme", None)
        if callable(fn):
            try:
                fn()
            except (RuntimeError, AttributeError):
                pass
        # 立即执行样式往返：左侧标签 / 列表等不会滞后一帧
        repolish_all(w)
        try:
            w.update()
        except RuntimeError:
            pass
