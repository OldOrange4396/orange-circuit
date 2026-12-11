"""Shared geometry for text centered on a symbol anchor."""

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QFontMetricsF


def text_block(font, text):
    metrics = QFontMetricsF(font)
    lines = str(text).split("\n")
    widths = [metrics.horizontalAdvance(line) for line in lines]
    height = metrics.height() + (len(lines) - 1) * metrics.lineSpacing()
    width = max(widths)
    return QRectF(-width / 2, -height / 2, width, height), metrics, lines, widths


def draw_centered_text(painter, point, text, *, draw_text=None):
    draw_text = painter.drawText if draw_text is None else draw_text
    bounds, metrics, lines, widths = text_block(painter.font(), text)
    baseline = point.y() + bounds.top() + metrics.ascent()
    for index, (line, width) in enumerate(zip(lines, widths)):
        draw_text(QPointF(point.x() - width / 2, baseline + index * metrics.lineSpacing()), line)
