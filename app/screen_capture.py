"""桌面区域截图：框选后返回原始像素，Esc 或右键取消。"""
import math

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QDialog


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
