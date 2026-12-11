"""设备类型的内置图标与本机图标选择。"""
import json
from base64 import b64decode
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from . import category_presentation, theme
from .branch_tree import iter_tree_items

_ROLE = Qt.ItemDataRole.UserRole + 33
_PREFERENCES_KEY = "ui/device_category_icons"
_CUSTOM_ICONS_KEY = "ui/custom_device_category_icons"
_RELEASED_TYPE_SYMBOLS = {
    "custom_1795072727751": "indicator_lamp",
    "custom_1794836117447": "solenoid_valve",
    "custom_8700336186a74bc2a46a16721ebb0549": "engine",
    "custom_d58ca62049124cad861a344b03c5bb1e": "isolated_transmitter",
    "custom_5f3be2d96bdc4fcf90f85083e3c9caf3": "joystick",
}
_RELEASED_LABEL_SYMBOLS = {
    "显示屏": "display",
    "蜂鸣器": "buzzer",
    "电磁阀": "solenoid_valve",
    "gnd": "ground",
    "调试接头": "debug_connector",
    "泵": "pump",
    "马达": "motor_symbol",
    "电机驱动器": "motor_driver",
    "电机": "motor_housing",
    "电池": "battery",
    "动力电池": "battery",
    "散热器": "heat_sink",
    "电阻": "resistor",
    "二极管": "diode",
    "三极管": "transistor",
    "变频器": "inverter",
    "插头": "plug",
    "遥控接收器": "remote_receiver",
    "发动机": "engine",
    "隔离变送器": "isolated_transmitter",
    "电控手柄": "joystick",
}

# 同一设备族使用相近的图标颜色，深色主题下使用更亮的线条。
_COLORS = {
    "blue": ("#315c94", "#91bdff"),
    "teal": ("#167060", "#7cd2be"),
    "orange": ("#a05222", "#ffbd87"),
    "purple": ("#7546a0", "#cba9f5"),
    "red": ("#a33e54", "#f3a4b3"),
    "slate": ("#526b83", "#aabfd5"),
}
_FOLDER_COLORS = {"cabinet": "red", "inside": "teal", "outside": "orange",
                  "cabinet_connectors": "blue"}
_DETAIL_COLORS = {
    "blue": ("#265d9e", "#93c3ff"),
    "teal": ("#0f6d66", "#7bd9ce"),
    "green": ("#2d7041", "#a5d891"),
    "orange": ("#a35019", "#ffc087"),
    "red": ("#ad3d50", "#ff9da9"),
}
_SYMBOL_COLORS = {
    "cabinet": "blue", "controller": "blue", "display": "blue",
    "sensor": "teal", "terminal": "teal", "ground": "teal", "pump": "teal",
    "power": "orange", "battery": "orange", "indicator_lamp": "orange",
    "solenoid_valve": "teal",
    "relay": "purple", "contactor": "purple", "inverter": "purple", "motor_driver": "purple",
    "motor_symbol": "purple", "motor_housing": "purple", "remote_receiver": "purple",
    "breaker": "red", "switch": "red", "buzzer": "red",
    "debug_connector": "blue", "plug": "blue", "resistor": "orange",
    "diode": "purple", "transistor": "purple", "heat_sink": "teal",
    "engine": "orange", "isolated_transmitter": "teal", "joystick": "blue",
}


def _symbol_key(category, label):
    return _RELEASED_TYPE_SYMBOLS.get(category) or _RELEASED_LABEL_SYMBOLS.get(
        (label or "").strip().casefold(), category or "other")


def _symbol(category, color, size):
    pm = theme.icon_pixmap(size)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(size / 16, size / 16)
    pen = QPen(color, 1.25, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
               Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    def line(x1, y1, x2, y2):
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    def rect(x, y, w, h):
        painter.drawRect(QRectF(x, y, w, h))

    def polyline(*points):
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))

    def circle(x, y, radius):
        painter.drawEllipse(QPointF(x, y), radius, radius)

    def accent(tone):
        pen.setColor(QColor(_DETAIL_COLORS[tone][int(theme.is_dark(theme.current()))]))
        painter.setPen(pen)

    if category == "relay":
        painter.setBrush(theme.icon_fill(color))
        rect(4, 4.5, 8, 7)
        line(1.5, 8, 4, 8)
        line(12, 8, 14.5, 8)
        accent("orange")
        line(6, 10, 10, 6)
    elif category == "contactor":
        rect(2.5, 4, 11, 8)
        for x in (5, 8, 11):
            line(x, 2, x, 6)
            line(x, 10, x, 14)
            line(x, 10, x + 1, 7)
    elif category == "controller":
        painter.setBrush(theme.icon_fill(color))
        rect(4, 3.5, 8, 9)
        for y in (5.5, 8, 10.5):
            line(1.5, y, 4, y)
            line(12, y, 14.5, y)
        accent("green")
        painter.drawEllipse(QPointF(6.5, 6), 0.5, 0.5)
    elif category == "sensor":
        painter.drawEllipse(QPointF(5, 8), 2.7, 2.7)
        accent("blue")
        painter.drawArc(QRectF(4.5, 3.8, 7.5, 8.4), -48 * 16, 96 * 16)
        painter.drawArc(QRectF(3, 1.5, 12, 13), -48 * 16, 96 * 16)
    elif category in ("switch", "breaker"):
        if category == "breaker":
            rect(1.5, 3, 13, 10.5)
        painter.drawEllipse(QPointF(4.5, 10), 0.9, 0.9)
        painter.drawEllipse(QPointF(11.5, 10), 0.9, 0.9)
        line(5.2, 9.3, 10.8, 6)
    elif category == "power":
        rect(2, 4.7, 11.6, 6.6)
        line(13.7, 6.8, 15, 6.8)
        line(13.7, 9.2, 15, 9.2)
        line(4, 8, 7, 8)
        line(5.5, 6.5, 5.5, 9.5)
        line(9.5, 8, 11.5, 8)
    elif category == "terminal":
        rect(2, 4.5, 12, 7)
        painter.drawEllipse(QPointF(5, 8), 1.25, 1.25)
        painter.drawEllipse(QPointF(11, 8), 1.25, 1.25)
        line(6.3, 8, 9.7, 8)
    elif category == "cabinet":
        painter.setBrush(theme.icon_fill(color))
        rect(3, 2, 10, 12)
        accent("orange")
        line(9.5, 7, 9.5, 9)
        pen.setColor(color)
        painter.setPen(pen)
        line(4.5, 14, 4.5, 15)
        line(11.5, 14, 11.5, 15)
    elif category == "display":
        painter.setBrush(theme.icon_fill(color))
        painter.drawRoundedRect(QRectF(1.5, 2.5, 13, 8.5), 1, 1)
        accent("teal")
        line(4, 8, 6.5, 8)
        line(8.6, 6, 12, 6)
        pen.setColor(color)
        painter.setPen(pen)
        line(8, 11, 8, 14)
        line(5, 14, 11, 14)
    elif category == "buzzer":
        polyline((1.5, 6), (4, 6), (7.5, 3.5), (7.5, 12.5),
                 (4, 10), (1.5, 10), (1.5, 6))
        accent("orange")
        painter.drawArc(QRectF(6, 5, 5, 6), -55 * 16, 110 * 16)
        painter.drawArc(QRectF(5, 2.5, 9, 11), -55 * 16, 110 * 16)
    elif category == "solenoid_valve":
        painter.setBrush(theme.icon_fill(color))
        rect(1.7, 8, 6.3, 4.8)
        rect(8, 8, 6.3, 4.8)
        line(5, 12.8, 5, 14.5)
        line(11, 12.8, 11, 14.5)
        line(3.2, 11, 6.5, 9.4)
        polyline((10, 9.5), (12, 11), (10, 11))
        accent("orange")
        painter.setBrush(theme.icon_fill(pen.color()))
        rect(5.3, 2.3, 5.4, 3.8)
        line(6.5, 5.2, 9.5, 3.2)
        line(8, 6.2, 8, 7.7)
    elif category == "ground":
        line(8, 2, 8, 7.5)
        line(2.5, 7.5, 13.5, 7.5)
        line(4.5, 10.5, 11.5, 10.5)
        line(6.5, 13.5, 9.5, 13.5)
    elif category == "debug_connector":
        polyline((2, 4.8), (5, 4.8), (5, 2.8), (11, 2.8), (11, 4.8),
                 (14, 4.8), (14, 11.2), (2, 11.2), (2, 4.8))
        for x in (5, 8, 11):
            circle(x, 8, 0.45)
            line(x, 11.2, x, 14)
    elif category == "indicator_lamp":
        painter.setBrush(theme.icon_fill(color))
        painter.drawEllipse(QPointF(8, 8.8), 4.5, 4.5)
        line(5, 5.8, 11, 11.8)
        line(11, 5.8, 5, 11.8)
        accent("red")
        line(8, 1, 8, 2.4)
        line(2, 3, 3, 4)
        line(14, 3, 13, 4)
    elif category == "pump":
        circle(7, 9, 4.5)
        line(1, 9, 2.5, 9)
        polyline((7, 4.5), (7, 2), (14.5, 2))
        polyline((5.8, 6.7), (9.7, 9), (5.8, 11.3), (5.8, 6.7))
    elif category == "motor_symbol":
        circle(8, 8, 5.5)
        line(1, 8, 2.5, 8)
        line(13.5, 8, 15, 8)
        polyline((5.5, 10.5), (5.5, 5.5), (8, 8.3), (10.5, 5.5), (10.5, 10.5))
    elif category == "motor_driver":
        rect(3.1, 3.4, 9.8, 9.2)
        for y in (5.5, 10.5):
            line(1.2, y, 3.1, y)
            line(12.9, y, 14.8, y)
        polyline((5, 9.5), (6.4, 9.5), (6.4, 6.5), (9.6, 6.5), (9.6, 9.5), (11, 9.5))
    elif category == "motor_housing":
        painter.drawRoundedRect(QRectF(3, 4, 9, 8), 1.4, 1.4)
        line(1, 6, 3, 6)
        line(1, 10, 3, 10)
        line(12, 8, 15, 8)
        line(5.5, 6, 5.5, 10)
        line(8, 6, 8, 10)
        line(5, 13.7, 10, 13.7)
    elif category == "battery":
        rect(2.5, 4.5, 10, 7)
        polyline((12.5, 6.2), (14.5, 6.2), (14.5, 9.8), (12.5, 9.8))
        line(4.5, 8, 7.2, 8)
        line(5.9, 6.6, 5.9, 9.4)
        line(9.3, 8, 10.7, 8)
    elif category == "heat_sink":
        rect(2, 11, 12, 2)
        for x in (2, 6, 10, 14):
            line(x, 3, x, 11)
    elif category == "resistor":
        rect(3.3, 5.7, 9.4, 4.6)
        line(1, 8, 3.3, 8)
        line(12.7, 8, 15, 8)
    elif category == "diode":
        polyline((5, 4), (10, 8), (5, 12), (5, 4))
        line(10, 4, 10, 12)
        line(1, 8, 5, 8)
        line(10, 8, 15, 8)
    elif category == "transistor":
        circle(8.2, 8, 6.1)
        line(1, 8, 6.2, 8)
        line(6.2, 4.9, 6.2, 11.1)
        polyline((6.2, 6.6), (10.3, 4.3), (10.3, 1.2))
        polyline((6.2, 9.4), (10.3, 11.7), (10.3, 14.8))
        polyline((8.1, 11.9), (10.3, 11.7), (9.3, 9.8))
    elif category == "inverter":
        rect(2, 2.8, 12, 10.4)
        line(2, 13.2, 14, 2.8)
        line(4.3, 5.1, 7.3, 5.1)
        line(4.3, 7.1, 6, 7.1)
        polyline((7.8, 10.7), (9, 9.1), (10.5, 10.7), (12, 9.1))
    elif category == "plug":
        polyline((5, 5.1), (11, 5.1), (11, 9.4), (9.5, 11.2),
                 (6.5, 11.2), (5, 9.4), (5, 5.1))
        line(6.4, 2, 6.4, 5.1)
        line(9.6, 2, 9.6, 5.1)
        line(8, 11.2, 8, 14.5)
    elif category == "remote_receiver":
        rect(3.3, 8.3, 9.4, 5)
        line(8, 5, 8, 8.3)
        circle(8, 10.8, 0.65)
        painter.drawArc(QRectF(4.45, 1.45, 7.1, 7.1), 38 * 16, 104 * 16)
        painter.drawArc(QRectF(6.2, 3.2, 3.6, 3.6), 38 * 16, 104 * 16)
    elif category == "engine":
        painter.setBrush(theme.icon_fill(color))
        painter.drawPolygon([
            QPointF(x, y) for x, y in (
                (3.5, 5.5), (5.5, 5.5), (7, 4), (10.5, 4), (12, 6),
                (14.5, 6), (14.5, 11), (12, 11), (11, 12.5),
                (6.5, 12.5), (5, 10.5), (3.5, 10.5),
            )
        ])
        line(5.5, 2, 11, 2)
        line(8.25, 2, 8.25, 4)
        line(1.4, 6, 1.4, 10)
        line(1.4, 8, 3.5, 8)
    elif category == "isolated_transmitter":
        painter.setBrush(theme.icon_fill(color))
        rect(3, 2.5, 10, 11)
        line(1, 8, 6.25, 8)
        polyline((5, 6.5), (6.5, 8), (5, 9.5))
        line(9.75, 8, 15, 8)
        accent("orange")
        for y in (4.5, 7.5, 10.5):
            line(8, y, 8, y + 1)
    elif category == "joystick":
        painter.setBrush(theme.icon_fill(color))
        painter.drawRoundedRect(QRectF(2, 11, 12, 3), 0.8, 0.8)
        painter.drawArc(QRectF(5, 8.5, 6, 5), 0, 180 * 16)
        line(8, 8.5, 10.5, 5.5)
        accent("orange")
        circle(11.7, 4, 1.9)
    else:
        painter.drawPolygon([QPointF(8, 2), QPointF(14, 5.4), QPointF(14, 11),
                             QPointF(8, 14.5), QPointF(2, 11), QPointF(2, 5.4)])
        line(2, 5.4, 8, 8.7)
        line(14, 5.4, 8, 8.7)
        line(8, 8.7, 8, 14.5)
    painter.end()
    return pm


@lru_cache(maxsize=128)
def _icon(category, theme_key, size=16):
    if category is True:
        return theme.folder_icon()
    shade = int(theme.is_dark(theme_key))
    if category.startswith("folder:"):
        kind = category.split(":", 1)[1]
        return theme.folder_icon(color=_COLORS[_FOLDER_COLORS[kind]][shade])
    color = QColor(_COLORS[_SYMBOL_COLORS.get(category, "slate")][shade])
    return theme.icon_from_pixmap(_symbol(category, color, size))


@lru_cache(maxsize=1)
def preferences():
    try:
        data = json.loads(QSettings().value(_PREFERENCES_KEY, "{}", type=str))
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_preferences(values):
    QSettings().setValue(_PREFERENCES_KEY, json.dumps(values))
    preferences.cache_clear()


@lru_cache(maxsize=1)
def custom_icons():
    settings = QSettings()
    settings.beginGroup(_CUSTOM_ICONS_KEY)
    records = {}
    for key in settings.childKeys():
        try:
            record = json.loads(settings.value(key, "", type=str))
            if isinstance(record, dict) and isinstance(record.get("name"), str):
                records[key] = record
        except (TypeError, ValueError):
            continue
    return records


def save_custom_icons(new_icons):
    settings = QSettings()
    settings.beginGroup(_CUSTOM_ICONS_KEY)
    for key, record in new_icons.items():
        settings.setValue(key, json.dumps(record, ensure_ascii=False))
    settings.endGroup()
    custom_icons.cache_clear()
    _custom_icon.cache_clear()


@lru_cache(maxsize=256)
def _custom_icon(png):
    pixmap = QPixmap()
    try:
        pixmap.loadFromData(b64decode(png, validate=True), "PNG")
    except (TypeError, ValueError):
        return QIcon()
    return QIcon(pixmap) if not pixmap.isNull() else QIcon()


def imported_icon(record):
    return _custom_icon(record.get("png", ""))


def symbol_choices():
    from .db import DEFAULT_CATEGORIES
    names = {key: label for label, key in _RELEASED_LABEL_SYMBOLS.items()}
    names.update(dict(DEFAULT_CATEGORIES))
    names.update(ground="GND", indicator_lamp="指示灯", battery="电池")
    return [(symbol, names.get(symbol, symbol))
            for symbol in dict.fromkeys([*_SYMBOL_COLORS, "other"])]


def symbol_icon(symbol, size=16):
    record = custom_icons().get(symbol)
    if record:
        return imported_icon(record)
    return _icon(symbol, theme.current(), size)


def category_icon(category, label=None, *, use_override=True, size=16):
    symbol = preferences().get(category) if use_override else None
    return symbol_icon(symbol or _symbol_key(category, label), size)


def _stored_icon(key):
    if isinstance(key, (tuple, list)):
        return category_icon(*key)
    return _icon(key, theme.current())


def set_item_icon(item, category="other", *, label=None, folder=False):
    if isinstance(folder, str) and folder in _FOLDER_COLORS:
        key = f"folder:{folder}"
    else:
        key = True if folder else (category, label)
    item.setData(0, _ROLE, key)
    item.setIcon(0, _stored_icon(key))


def refresh_tree(tree):
    for item in iter_tree_items(tree):
        key = item.data(0, _ROLE)
        if key is not None:
            item.setIcon(0, _stored_icon(key))


def refresh_combo(combo):
    for i in range(combo.count()):
        key = combo.itemData(i, _ROLE)
        if key:
            combo.setItemIcon(i, _stored_icon(key))


def add_combo_item(combo, category, label, *, display=None):
    combo.setProperty("localizedCategoryLabels", True)
    text = category_presentation.label(category, label) if display is None else display
    combo.addItem(category_icon(category, label), text, category)
    combo.setItemData(combo.count() - 1, (category, label), _ROLE)
