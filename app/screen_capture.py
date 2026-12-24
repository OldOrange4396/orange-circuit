"""桌面区域截图：框选后返回原始像素，Esc 或右键取消。"""
import math
import time

from PySide6.QtCore import QBuffer, QByteArray, QPoint, QRect, QRectF, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMessageBox, QToolButton

from . import drawing_icons, i18n, theme
from .gallery import gallery

CAPTURE_HIDE_KEY = "image_assets/capture_hide_windows"


class RegionCaptureDialog(QDialog):
    def __init__(self, snapshot, desktop_rect):
        super().__init__(None, Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.snapshot = snapshot
        self.result_image = None
        self._start = None
        self._selection = QRect()
        self.setWindowTitle("截图")
        self.setGeometry(desktop_rect)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.snapshot)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 100))
        if not self._selection.isEmpty():
            painter.save()
            painter.setClipRect(self._selection)
            painter.drawPixmap(0, 0, self.snapshot)
            painter.restore()
            painter.setPen(QPen(QColor("#2196f3"), 1))
            painter.drawRect(self._selection.adjusted(0, 0, -1, -1))
        painter.setPen(QColor("white"))
        painter.setFont(QFont("Microsoft YaHei", 11))
        painter.fillRect(QRect(16, 16, 390, 36), QColor(0, 0, 0, 190))
        painter.drawText(QRect(26, 16, 370, 36), Qt.AlignmentFlag.AlignVCenter,
                         "拖动框选截图，松开完成；Esc 或右键取消")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.reject()
        elif event.button() == Qt.MouseButton.LeftButton:
            self._start = event.position().toPoint()
            self._selection = QRect()
            self.update()

    def _update_selection(self, point):
        self._selection = QRect(self._start, point).normalized().intersected(self.rect())
        self.update()

    def mouseMoveEvent(self, event):
        if self._start is not None:
            self._update_selection(event.position().toPoint())

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._start is None:
            return
        self._update_selection(event.position().toPoint())
        self._start = None
        rect = self._selection
        if rect.width() < 3 or rect.height() < 3:
            return
        ratio = self.snapshot.devicePixelRatio()
        # QPixmap.copy 使用物理像素，选区使用逻辑坐标；保留高 DPI 截图清晰度。
        physical = QRect(math.floor(rect.x()*ratio), math.floor(rect.y()*ratio),
                         math.ceil(rect.width()*ratio), math.ceil(rect.height()*ratio))
        self.result_image = self.snapshot.copy(physical).toImage()
        self.result_image.setDevicePixelRatio(1)
        self.accept()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
        else:
            super().keyPressEvent(event)


def capture_screen_region():
    screens = QGuiApplication.screens()
    if not screens:
        raise OSError("未找到可截图的屏幕。")
    desktop = QRect()
    for screen in screens:
        desktop = desktop.united(screen.geometry())
    ratio = max(screen.devicePixelRatio() for screen in screens)
    snapshot = QPixmap(math.ceil(desktop.width()*ratio), math.ceil(desktop.height()*ratio))
    snapshot.setDevicePixelRatio(ratio)
    snapshot.fill(Qt.GlobalColor.black)
    painter = QPainter(snapshot)
    try:
        for screen in screens:
            pixmap = screen.grabWindow(0)
            if pixmap.isNull():
                raise OSError("无法截取屏幕，请检查系统的屏幕录制权限。")
            target = screen.geometry().translated(-desktop.topLeft())
            painter.drawPixmap(QRectF(target), pixmap, QRectF(pixmap.rect()))
    finally:
        painter.end()
    dialog = RegionCaptureDialog(snapshot, desktop)
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return dialog.result_image
    return None


def encode_png_bytes(image):
    """把 QImage 编码为 PNG 字节流；失败返回 None。"""
    if image is None or image.isNull():
        return None
    raw = QByteArray()
    buf = QBuffer(raw)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    ok = image.save(buf, "PNG")
    buf.close()
    return bytes(raw) if ok else None


def style_capture_button(btn):
    """按所在工具栏类型统一截图按钮外观，并确保图标在下拉三角左侧严格居中。"""
    btn.setIcon(drawing_icons.tool_icon("capture"))
    variant = btn.property("captureButtonVariant") or "push"
    colors = theme.palette(theme.current())
    bg = colors.get("btn_bg", "#eef1f5")
    border = colors.get("border", "#c8cfd8")
    hover = colors.get("btn_hover", "#e2ecf8")
    pressed = colors.get("btn_pressed") or hover
    fg = colors.get("fg") or colors.get("text") or ("#e0e0e0" if theme.is_dark(theme.current()) else "#222222")
    if variant == "icon_tool":
        # 与附件栏 34x34 默认 QToolButton 外观完全一致，左侧 34px 区域内 20x20 图标严格居中
        arrow_w = 14
        btn.setIconSize(QSize(20, 20))
        btn.setFixedSize(34 + arrow_w, 34)
        btn.setStyleSheet(
            f"QToolButton{{padding:0 {arrow_w}px 0 0;border:1px solid {border};border-radius:4px;"
            f"background:{bg};color:{fg};}}"
            f"QToolButton:hover{{background:{hover};}}"
            f"QToolButton:pressed{{background:{pressed};}}"
            f"QToolButton::menu-button{{subcontrol-origin:border;subcontrol-position:top right;"
            f"width:{arrow_w}px;border-left:1px solid {border};"
            f"border-top-right-radius:4px;border-bottom-right-radius:4px;}}"
            f"QToolButton::menu-button:hover{{background:{hover};}}"
        )
    else:
        # 与插头图示 / 柜内布局图旁的 QPushButton 外观与高度完全一致
        arrow_w = 16
        btn.setIconSize(QSize(16, 16))
        btn.setStyleSheet(
            f"QToolButton{{padding:3px {arrow_w + 8}px 3px 10px;border:1px solid {border};"
            f"border-radius:4px;background:{bg};color:{fg};}}"
            f"QToolButton:hover{{background:{hover};}}"
            f"QToolButton:pressed{{background:{pressed};}}"
            f"QToolButton::menu-button{{subcontrol-origin:border;subcontrol-position:top right;"
            f"width:{arrow_w}px;border-left:1px solid {border};"
            f"border-top-right-radius:4px;border-bottom-right-radius:4px;}}"
            f"QToolButton::menu-button:hover{{background:{hover};}}"
        )


def make_capture_button(parent, on_click, *, tooltip="", icon_only=False, icon_size=20, fixed_size=None):
    """创建与导航栏一致的截图按钮（含下拉选项“截图时隐藏软件窗口”）。"""
    btn = QToolButton(parent)
    btn.setText(i18n.tr("截图"))
    if tooltip:
        btn.setToolTip(i18n.tr(tooltip))
    btn.setAccessibleName(i18n.tr("截图"))
    btn.setProperty("captureButtonVariant", "icon_tool" if icon_only else "push")
    if icon_only:
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
    else:
        btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    menu = QMenu(btn)
    act_hide = menu.addAction(i18n.tr("截图时隐藏软件窗口"))
    act_hide.setCheckable(True)
    act_hide.toggled.connect(lambda checked: QSettings().setValue(CAPTURE_HIDE_KEY, checked))
    menu.aboutToShow.connect(
        lambda a=act_hide: a.setChecked(QSettings().value(CAPTURE_HIDE_KEY, False, type=bool)))
    btn.setMenu(menu)
    btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
    btn.clicked.connect(on_click)
    style_capture_button(btn)
    return btn


def run_screen_capture(owner, on_captured, *, save_to_gallery=True):
    """执行与导航栏一致的区域截图，成功后调用 on_captured(image, png_bytes, filename)。"""
    if getattr(owner, "_capture_pending", False):
        return
    owner._capture_pending = True
    hidden = []
    if QSettings().value(CAPTURE_HIDE_KEY, False, type=bool):
        hidden = [
            w for w in QApplication.topLevelWidgets()
            if w.isVisible() and not w.isMinimized()
            and w.windowType() not in (Qt.WindowType.Popup, Qt.WindowType.ToolTip)
        ]
        for w in hidden:
            w.hide()

    def _finish():
        image, error = None, None
        try:
            image = capture_screen_region()
        except Exception as exc:
            error = exc
        finally:
            owner._capture_pending = False
            for w in hidden:
                w.show()
            owner.raise_()
            owner.activateWindow()
        if error is not None:
            QMessageBox.warning(owner, i18n.tr("截图失败"), str(error))
            return
        if image is None or image.isNull():
            return
        png = encode_png_bytes(image)
        if not png:
            QMessageBox.warning(owner, i18n.tr("截图失败"), i18n.tr("无法保存截图图片。"))
            return
        fname = time.strftime("截图_%Y%m%d_%H%M%S") + ".png"
        if save_to_gallery:
            try:
                gallery().add_screenshot(fname, png)
            except Exception:
                pass
        on_captured(image, png, fname)

    QTimer.singleShot(250 if hidden else 0, _finish)
