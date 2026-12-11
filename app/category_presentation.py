"""本机设备类型的语言名称，分类标识和设备库数据独立保存。"""
import json
from functools import lru_cache

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

from . import i18n

LANGUAGES = ("zh", "en")
FIXED_CABINET_CATEGORY = "cabinet"
FIXED_CABINET_LABEL = "柜子"
_KEY = "ui/device_category_names"


@lru_cache(maxsize=1)
def _names():
    try:
        data = json.loads(QSettings().value(_KEY, "{}", type=str))
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def reset_cache():
    _names.cache_clear()


def fixed_category(category, path=""):
    return category == FIXED_CABINET_CATEGORY and not path


def category_deletion_protected(category, path=""):
    return not path and (category == "terminal" or fixed_category(category))


def names_for(category, source, *, path=""):
    if fixed_category(category, path):
        return {"zh": FIXED_CABINET_LABEL,
                "en": i18n.EN_MAP.get(FIXED_CABINET_LABEL, "Cabinet")}
    stored = _names().get(category, {}).get(path)
    if stored is None:
        stored = {"zh": source}
    zh = stored.get("zh", "")
    en = stored.get("en") or i18n.EN_MAP.get(zh or source, "")
    return {"zh": zh, "en": en}


def label(category, source, *, path="", language=None):
    names = names_for(category, source, path=path)
    lang = language or i18n.lang()
    return names.get(lang) or next((value for value in names.values() if value), source)


def subcategory_label(category, path):
    return label(category, path.rsplit("/", 1)[-1], path=path)


def display_path(category, path):
    parts = path.split("/") if path else []
    return "/".join(subcategory_label(category, "/".join(parts[:i + 1]))
                    for i in range(len(parts)))


def save_names(edits):
    if not edits:
        return
    data = json.loads(json.dumps(_names()))
    for (category, path), names in edits.items():
        if not fixed_category(category, path):
            data.setdefault(category, {})[path] = names
    _save(data)


def _save(data):
    QSettings().setValue(_KEY, json.dumps(data, ensure_ascii=False))
    reset_cache()


def remember_new(category, source, *, path="", language=None):
    save_names({(category, path): {language or i18n.lang(): source}})


def move_subcategory(category, source, target, *, remove_root=False):
    data = json.loads(json.dumps(_names()))
    paths = data.get(category, {})
    moved = {p: paths.pop(p) for p in list(paths)
             if p == source or p.startswith(source + "/")}
    for path, names in moved.items():
        if remove_root and path == source:
            continue
        suffix = path[len(source):].lstrip("/")
        replacement = "/".join(filter(None, (target, suffix)))
        paths.setdefault(replacement, names)
    if moved:
        _save(data)


class CategoryLanguageTable(QTableWidget):
    def __init__(self, db, parent=None):
        super().__init__(0, 3, parent)
        self.setHorizontalHeaderLabels([i18n.tr("设备库类型"), "中文", "English"])
        self.verticalHeader().hide()
        for column in range(3):
            self.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self._entries = []
        if db is None:
            return
        for key, source in db.list_categories():
            self._add(key, "", source, source)
            for path in db.list_subcategories(key):
                self._add(key, path, path.rsplit("/", 1)[-1], source + " / " + path)

    def _add(self, key, path, source, identity):
        row = self.rowCount()
        self.insertRow(row)
        item = QTableWidgetItem(identity)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        item.setToolTip(identity)
        self.setItem(row, 0, item)
        names = names_for(key, source, path=path)
        for col, lang in enumerate(LANGUAGES, 1):
            cell = QTableWidgetItem(names[lang])
            if fixed_category(key, path):
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.setItem(row, col, cell)
        self._entries.append((key, path, names))

    def edits(self):
        changes = {}
        for row, (key, path, original) in enumerate(self._entries):
            names = {lang: self.item(row, index).text().strip()
                     for index, lang in enumerate(LANGUAGES, 1)}
            if names != original:
                changes[key, path] = names
        return changes
