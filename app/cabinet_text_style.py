"""开孔图和柜内布局图的名称文字样式。"""
import json

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFontComboBox, QFormLayout, QPushButton, QWidget,
)

from . import i18n
from .color_dialog import choose_color


DIMENSION_SIZE_DEFAULT = 8.0
DIMENSION_SIZE_KEY = "cabinet_text/dimension_size"
DIMENSION_SNAP_SIZE_KEY = "ui/hole_dim_snap_size"
DIMENSION_SNAP_SIZE_RANGE = (4, 30)
DEFAULT_FONT = "Microsoft YaHei"
DEFAULT_NAME_SIZE = 7.0
DEFAULT_NAME_COLOR = "#00796b"
NAME_STYLE_KINDS = ("hole", "layout")


def _project_setting(db, key):
    if db is None:
        return None
    getter = getattr(db, "get_setting", None)
    if getter is None:
        return None
    try:
        return getter(key)
    except Exception:
        return None


def dimension_snap_size():
    size = QSettings().value(DIMENSION_SNAP_SIZE_KEY, 10, type=int)
    return max(DIMENSION_SNAP_SIZE_RANGE[0], min(DIMENSION_SNAP_SIZE_RANGE[1], size))


def default_dimension_size(db=None):
    raw = _project_setting(db, DIMENSION_SIZE_KEY)
    if raw is not None and str(raw).strip() != "":
        try:
            size = float(raw)
            if 5 <= size <= 96:
                return size
        except (TypeError, ValueError):
            pass
    try:
        size = QSettings().value(DIMENSION_SIZE_KEY, DIMENSION_SIZE_DEFAULT, type=float)
    except (TypeError, ValueError):
        return DIMENSION_SIZE_DEFAULT
    return size if 5 <= size <= 96 else DIMENSION_SIZE_DEFAULT


def save_default_dimension_size(size, db=None):
    val = float(size)
    QSettings().setValue(DIMENSION_SIZE_KEY, val)
    if db is not None and hasattr(db, "set_setting"):
        db.set_setting(DIMENSION_SIZE_KEY, f"{val:g}")


def default_name_style(kind, *, linked=False, db=None):
    settings = QSettings()
    prefix = f"cabinet_text/{kind}/"

    font = _project_setting(db, prefix + "font")
    if not font or not str(font).strip():
        font = settings.value(prefix + "font", DEFAULT_FONT, type=str) or DEFAULT_FONT
    else:
        font = str(font)

    size = None
    raw_size = _project_setting(db, prefix + "size")
    if raw_size is not None and str(raw_size).strip() != "":
        try:
            parsed = float(raw_size)
            if 1 <= parsed <= 96:
                size = parsed
        except (TypeError, ValueError):
            pass
    if size is None:
        try:
            parsed = settings.value(prefix + "size", DEFAULT_NAME_SIZE, type=float)
            size = parsed if 1 <= parsed <= 96 else DEFAULT_NAME_SIZE
        except (TypeError, ValueError):
            size = DEFAULT_NAME_SIZE

    color = _project_setting(db, prefix + "color")
    if not color or not str(color).strip():
        color = settings.value(prefix + "color", DEFAULT_NAME_COLOR, type=str) or DEFAULT_NAME_COLOR
    else:
        color = str(color)

    return {"font": font, "size": size, "color": color}


def save_default_name_style(kind, style, db=None):
    settings = QSettings()
    for field, value in style.items():
        key = f"cabinet_text/{kind}/{field}"
        settings.setValue(key, value)
        if db is not None and hasattr(db, "set_setting"):
            db.set_setting(key, f"{value:g}" if isinstance(value, float) else str(value))


def persist_project_text_styles(db):
    """把当前生效的默认文字样式补写进工程文件（已有键值不覆盖），保证跨电脑打开与导出一致。"""
    if db is None or not hasattr(db, "set_setting"):
        return
    for kind in NAME_STYLE_KINDS:
        prefix = f"cabinet_text/{kind}/"
        effective = default_name_style(kind, db=db)
        for field, value in effective.items():
            key = prefix + field
            existing = _project_setting(db, key)
            if existing is None or str(existing).strip() == "":
                db.set_setting(key, f"{value:g}" if isinstance(value, float) else str(value))
    existing_dim = _project_setting(db, DIMENSION_SIZE_KEY)
    if existing_dim is None or str(existing_dim).strip() == "":
        db.set_setting(DIMENSION_SIZE_KEY, f"{default_dimension_size(db=db):g}")


def name_style(record, default):
    try:
        stored = json.loads(record.get("name_style") or "{}")
    except (ValueError, TypeError):
        return default
    return {**default, **stored} if isinstance(stored, dict) else default


class NameStyleEditor(QWidget):
    def __init__(self, default, parent=None, *, override=None):
        super().__init__(parent)
        style = name_style({"name_style": override}, default)
        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        self.follow_default = None
        if override is not None:
            self.follow_default = QCheckBox(i18n.tr("使用默认文字样式"))
            self.follow_default.setChecked(not override)
            form.addRow(self.follow_default)
        self.font_combo = QFontComboBox()
        self.font_combo.setCurrentFont(QFont(style["font"]))
        form.addRow(i18n.tr("字体"), self.font_combo)
        self.size_edit = QDoubleSpinBox()
        self.size_edit.setRange(1, 96)
        self.size_edit.setDecimals(1)
        self.size_edit.setSingleStep(0.5)
        self.size_edit.setValue(style["size"])
        form.addRow(i18n.tr("字号"), self.size_edit)
        self.color = QColor(style["color"])
        self.color_button = QPushButton()
        self._update_color()
        self.color_button.clicked.connect(self._choose_color)
        form.addRow(i18n.tr("颜色"), self.color_button)
        self.initial_values = self.values()
        if self.follow_default is not None:
            self.follow_default.toggled.connect(self._update_enabled)
            self._update_enabled(self.follow_default.isChecked())

    def _update_enabled(self, follow_default):
        for widget in (self.font_combo, self.size_edit, self.color_button):
            widget.setEnabled(not follow_default)

    def _update_color(self):
        self.color_button.setText(self.color.name().upper())
        ink = "#000000" if self.color.lightness() > 140 else "#ffffff"
        self.color_button.setStyleSheet(
            f"background-color:{self.color.name()};color:{ink};")

    def _choose_color(self):
        color = choose_color(self.color, self, i18n.tr("文字颜色"))
        if color.isValid():
            self.color = color
            self._update_color()

    def values(self):
        return {"font": self.font_combo.currentFont().family(),
                "size": self.size_edit.value(), "color": self.color.name()}

    def stored_override(self):
        if self.follow_default.isChecked():
            return ""
        return json.dumps(self.values(), ensure_ascii=False)
