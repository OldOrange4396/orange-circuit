"""OrangeCircuit 标志：优先使用网页端同一张 `设备库网页/logo.png`。

窗口图标、任务栏图标、关于对话框与起始页品牌徽标共用这一份图形；
若该文件缺失或无法解码，则回退到内置 QPainter 矢量绘制（浅绿外皮圆环 +
圆角橘瓣果肉 + 细长黄色闪电），保证程序不崩溃并写日志提示。
"""
import logging
import math
import os
import sys

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap,
                          QRadialGradient)

_LOG = logging.getLogger(__name__)
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)

PETALS = 8                      # 橘瓣数量
PETAL_SWEEP = 39.0              # 单瓣张角（剩余为瓣间白缝）

ORANGE = "#f08a2b"              # 果肉主橙色
ORANGE_DARK = "#d96512"
ORANGE_LIGHT = "#ffab45"

PEEL = "#c5e1a5"                # 橘皮：浅绿色（内圈亮色）
PEEL_DARK = "#8bc34a"           # 橘皮：浅绿色（外圈深一档）

LIGHT_YELLOW = "#ffe082"        # 浅黄色（其中一瓣果肉）
LIGHT_YELLOW_LIGHT = "#fff6c9"
LIGHT_PETAL = 1                 # 第几瓣改为浅黄色（0 起，1=右上这瓣）

BOLT_YELLOW = "#ffd23f"
BOLT_EDGE = PEEL_DARK             # 闪电轮廓线：与橘子外围橘皮同色（浅绿）


def _unit(deg):
    """角度 → 单位向量（QPainter 的 y 轴向下，故 sin 取负）。"""
    rad = math.radians(deg)
    return QPointF(math.cos(rad), -math.sin(rad))


def _pt(c, r, deg):
    u = _unit(deg)
    return QPointF(c.x() + u.x() * r, c.y() + u.y() * r)


def _petal_path(c, r_tip, r_out, a1, a2):
    """一瓣果肉：内尖圆角、两条直边、外缘圆弧、外侧两角圆角。"""
    rc_out = r_out * 0.14          # 外侧两角的圆角半径
    rc_tip = r_tip * 0.60          # 靠近橘子中心的尖角圆角
    delta = math.degrees(rc_out / r_out)      # 圆角在外缘圆弧上的角度偏移
    amp = (a1 + a2) / 2.0
    u1, u2, um = _unit(a1), _unit(a2), _unit(amp)
    tip = QPointF(c.x() + um.x() * r_tip, c.y() + um.y() * r_tip)
    tip1 = QPointF(tip.x() + u1.x() * rc_tip, tip.y() + u1.y() * rc_tip)
    tip2 = QPointF(tip.x() + u2.x() * rc_tip, tip.y() + u2.y() * rc_tip)
    out1 = _pt(c, r_out, a1)
    out2 = _pt(c, r_out, a2)
    side1 = QPointF(out1.x() - u1.x() * rc_out, out1.y() - u1.y() * rc_out)
    side2 = QPointF(out2.x() - u2.x() * rc_out, out2.y() - u2.y() * rc_out)

    path = QPainterPath()
    path.moveTo(tip1)
    path.lineTo(side1)
    path.quadTo(out1, _pt(c, r_out, a1 + delta))
    rect = QRectF(c.x() - r_out, c.y() - r_out, 2 * r_out, 2 * r_out)
    path.arcTo(rect, a1 + delta, (a2 - delta) - (a1 + delta))
    path.quadTo(out2, side2)
    path.lineTo(tip2)
    path.quadTo(tip, tip1)
    path.closeSubpath()
    return path


def _bolt_path(rect):
    """闪电形状：更细长（横向收窄后仍保留经典折线外形）。"""
    u = [(0.574, 0.00), (0.252, 0.54), (0.438, 0.54),
         (0.351, 1.00), (0.748, 0.46), (0.550, 0.46)]
    path = QPainterPath()
    for i, (x, y) in enumerate(u):
        p = QPointF(rect.left() + x * rect.width(),
                    rect.top() + y * rect.height())
        if i == 0:
            path.moveTo(p)
        else:
            path.lineTo(p)
    path.closeSubpath()
    return path


def draw_logo(painter, size):
    """在 (0,0,size,size) 区域内绘制标志（透明背景）。"""
    size = float(size)
    c = QPointF(size / 2.0, size / 2.0)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # 1) 橘瓣果肉：圆角果肉，缩小一圈，与浅绿橘皮之间留出空隙
    r_out = size * 0.315
    r_tip = size * 0.058
    step = 360.0 / PETALS
    for i in range(PETALS):
        a1 = 90.0 + i * step + (step - PETAL_SWEEP) / 2.0
        a2 = a1 + PETAL_SWEEP
        painter.setPen(Qt.PenStyle.NoPen)
        g = QRadialGradient(c, r_out)
        if i == LIGHT_PETAL:           # 其中一瓣改为浅黄色
            g.setColorAt(0.0, QColor(LIGHT_YELLOW_LIGHT))
            g.setColorAt(1.0, QColor(LIGHT_YELLOW))
        else:
            g.setColorAt(0.0, QColor(ORANGE_LIGHT))
            g.setColorAt(1.0, QColor(ORANGE if i % 2 == 0 else "#f57c1f"))
        painter.setBrush(g)
        painter.drawPath(_petal_path(c, r_tip, r_out, a1, a2))

    # 2) 中心小圆：收拢果肉，衬托闪电
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#ffffff"))
    painter.drawEllipse(c, size * 0.030, size * 0.030)

    # 3) 浅绿色“橘皮”外圈（先画，闪电随后压在上面并超出圆环）
    ring_r = size * 0.400
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(QColor(PEEL_DARK), size * 0.086,
                        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawEllipse(c, ring_r, ring_r)
    painter.setPen(QPen(QColor(PEEL), size * 0.060,
                        Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawEllipse(c, ring_r, ring_r)

    # 4) 细长闪电：纵向伸出橘子（越过橘瓣与橘皮），黑色轮廓线保证任何尺寸都清晰
    #    小尺寸（窗口图标 16~48px）适当加宽；16px 下黑边会糊成一根竖线，故不描边
    small = size < 64.0
    bw = size * (0.50 if size < 24.0 else (0.46 if small else 0.36))
    bh = size * 0.94
    brect = QRectF(c.x() - bw / 2.0, c.y() - bh / 2.0, bw, bh)
    path = _bolt_path(brect)
    painter.setBrush(QColor(BOLT_YELLOW))
    if size < 24.0:
        painter.setPen(Qt.PenStyle.NoPen)
    else:
        painter.setPen(QPen(QColor(BOLT_EDGE), max(0.75, size * 0.013),
                            Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))
    # 闪电整体顺时针旋转 31°（QPainter 的 y 轴向下，正角度即顺时针）
    painter.save()
    painter.translate(c)
    painter.rotate(31.0)
    painter.translate(-c)
    painter.drawPath(path)
    painter.restore()


def _logo_candidates():
    """logo.png 的候选路径：兼容源码运行与 PyInstaller 打包后运行。"""
    names = ("设备库网页", "logo.png")
    if getattr(sys, "frozen", False):
        # onefile 解包目录 / onedir 解包目录；以及 exe 同级目录
        meipass = getattr(sys, "_MEIPASS", "")
        bases = [meipass] if meipass else []
        bases.append(os.path.dirname(os.path.abspath(sys.executable)))
    else:
        bases = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]
    return [os.path.join(base, *names) for base in bases]


def logo_path():
    """返回实际命中的 logo.png 绝对路径；未找到时返回空字符串。"""
    for path in _logo_candidates():
        if os.path.isfile(path):
            return path
    return ""


def _missing_logo():
    _LOG.warning("未找到或无法读取 logo.png（期望路径：%s），已回退到内置矢量图标",
                 "；".join(_logo_candidates()))


def _source_pixmap():
    """读取网页端 logo.png；缺失或损坏时返回空 QPixmap 并记录日志。"""
    path = logo_path()
    if path:
        pm = QPixmap(path)
        if not pm.isNull():
            return pm
    _missing_logo()
    return QPixmap()


def _fallback_pixmap(size):
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    draw_logo(p, size)
    p.end()
    return pm


def _scaled(src, size):
    return src.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)


def logo_pixmap(size=256):
    src = _source_pixmap()
    if src.isNull():
        return _fallback_pixmap(size)
    return _scaled(src, size)


def logo_icon():
    src = _source_pixmap()
    if src.isNull():
        icon = QIcon()
        for s in ICON_SIZES:
            icon.addPixmap(_fallback_pixmap(s))
        return icon
    icon = QIcon()
    for s in ICON_SIZES:
        icon.addPixmap(_scaled(src, s))
    return icon


def save_logo(path, size=512):
    """把标志导出为 PNG（供安装包/文档使用）。"""
    return logo_pixmap(size).save(path)
