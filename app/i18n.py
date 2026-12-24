"""界面多语言（中文 / English）：运行时翻译控件文案，原文保留可随时还原。"""
from importlib import import_module

from PySide6.QtCore import QEvent, QLibraryInfo, QObject, QSettings, Qt, QTranslator
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox,
                               QDialogButtonBox, QGroupBox, QLabel, QLineEdit,
                               QListWidget, QMenu, QMessageBox, QPlainTextEdit,
                               QTabWidget, QTableWidget, QTextEdit, QTreeWidget,
                               QWidget)

from .i18n_en import EN_MAP as _BASE_MAP
from .i18n_en_recent import EN_MAP as _RECENT_MAP

# 词典按模块拆分维护（主窗口 / 对话框 / 窗口与图形 / 动态模板），此处统一合并
EN_MAP = dict(_BASE_MAP)
for _mod_name in ("i18n_en_dialogs", "i18n_en_windows", "i18n_en_data"):
    try:
        _mod = import_module(f".{_mod_name}", __package__)
        EN_MAP.update(getattr(_mod, "EN_MAP", {}) or {})
    except Exception:
        continue
EN_MAP.update(_RECENT_MAP)


def register_map(mapping) -> None:
    """合并外部词典并重置英文反查缓存。"""
    global _REVERSE
    try:
        EN_MAP.update(dict(mapping or {}))
    except (TypeError, ValueError):
        return
    _REVERSE = None


LANG_ZH = "zh"
LANG_EN = "en"

_LANG = LANG_ZH          # 当前语言："zh" / "en"

_STANDARD_BUTTON_ZH = (
    (QDialogButtonBox.StandardButton.Yes, "是", {"yes"}),
    (QDialogButtonBox.StandardButton.No, "否", {"no"}),
    (QDialogButtonBox.StandardButton.Cancel, "取消", {"cancel"}),
    (QDialogButtonBox.StandardButton.Ok, "确定", {"ok"}),
    (QDialogButtonBox.StandardButton.Save, "保存", {"save"}),
    (QDialogButtonBox.StandardButton.SaveAll, "全部保存", {"save all"}),
    (QDialogButtonBox.StandardButton.Discard, "放弃", {"discard"}),
    (QDialogButtonBox.StandardButton.Close, "关闭", {"close"}),
    (QDialogButtonBox.StandardButton.Retry, "重试", {"retry"}),
    (QDialogButtonBox.StandardButton.Ignore, "忽略", {"ignore"}),
    (QDialogButtonBox.StandardButton.Abort, "中止", {"abort"}),
    (QDialogButtonBox.StandardButton.Apply, "应用", {"apply"}),
    (QDialogButtonBox.StandardButton.Reset, "重置", {"reset"}),
    (QDialogButtonBox.StandardButton.RestoreDefaults, "恢复默认",
     {"restore defaults", "restore default"}),
    (QDialogButtonBox.StandardButton.Help, "帮助", {"help"}),
)
_KEY = "ui/language"     # QSettings 键
_BUSY = False            # 递归保护：翻译过程中不再触发翻译
_REVERSE = None          # 英文 → 中文 的反查表（用于恢复以 tr() 创建时的原文）


def lang() -> str:
    """当前界面语言（zh / en）。"""
    return _LANG


def set_lang(code) -> None:
    """设置当前语言：只有 "en" 视为英文，其它一律中文。"""
    global _LANG
    _LANG = LANG_EN if str(code or "").strip().lower() == "en" else LANG_ZH
    _sync_qt_language()


def _sync_qt_language():
    """原生输入框的右键菜单由 Qt 创建，跟随软件语言切换。"""
    app = QApplication.instance()
    if app is None:
        return
    translator = getattr(app, "_orange_qt_zh", None)
    if _LANG == LANG_ZH and translator is None:
        translator = QTranslator(app)
        if translator.load("qtbase_zh_CN", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
            app._orange_qt_zh = translator
            app.installTranslator(translator)
        else:
            translator.deleteLater()
    elif _LANG != LANG_ZH and translator is not None:
        app.removeTranslator(translator)
        app._orange_qt_zh = None
        translator.deleteLater()


def load_lang() -> str:
    """从 QSettings 读取语言并写回内存状态。"""
    try:
        code = QSettings().value(_KEY, LANG_ZH)
    except Exception:
        code = LANG_ZH
    set_lang(code)
    return _LANG


def save_lang(code) -> None:
    """切换语言并持久化到 QSettings。"""
    set_lang(code)
    try:
        QSettings().setValue(_KEY, _LANG)
    except Exception:
        pass


def tr(text) -> str:
    """英文模式返回词典译文；中文模式原样返回。"""
    if _LANG != LANG_EN:
        return text
    try:
        return EN_MAP.get(text, text)
    except TypeError:      # 不可哈希对象（极少见）
        return text


def trf(template, **kw) -> str:
    """动态文案：英文时先换模板，再 format；格式化失败返回模板本身。"""
    tmpl = tr(template) if _LANG == LANG_EN else template
    try:
        return tmpl.format(**kw)
    except (KeyError, IndexError, ValueError, AttributeError):
        return tmpl


def _reverse_map() -> dict:
    """英文译文 → 中文原文（仅唯一译文可反查，用于还原 tr() 创建时的原文）。"""
    global _REVERSE
    if _REVERSE is None:
        rev, dup = {}, set()
        for zh, en in EN_MAP.items():
            if not en or en in dup:
                continue
            if en in rev:
                dup.add(en)
                rev.pop(en, None)
            else:
                rev[en] = zh
        _REVERSE = rev
    return _REVERSE


def _original(cur):
    """记录控件原文：英文模式下若当前文本本身就是译文，则反查回中文原文。"""
    if not isinstance(cur, str):
        return cur
    if _LANG == LANG_EN:
        got = _reverse_map().get(cur)
        if got is not None:
            return got
    return cur


def _put(obj, cur, prefix):
    """按 src/last 双属性规则写入新文本；返回翻译后文本。"""
    src = obj.property(prefix + "_src")
    last = obj.property(prefix + "_last")
    if src is None or cur != last:
        src = _original(cur)
    if src is None:
        src = cur
    out = tr(src)
    obj.setProperty(prefix + "_src", src)
    obj.setProperty(prefix + "_last", out)
    return out


def _put_list(obj, cur_list, src_prop, last_prop):
    """列表型文本（下拉项 / 页签 / 表头 / 列表项）的 src/last 双属性规则。"""
    stored = obj.property(src_prop)
    last = obj.property(last_prop)
    if not isinstance(stored, list) or len(stored) != len(cur_list):
        stored = []
    if not isinstance(last, list) or len(last) != len(cur_list):
        last = []
    src_list, out_list = [], []
    for i, cur in enumerate(cur_list):
        src = stored[i] if i < len(stored) else None
        if src is None or cur != last[i]:
            src = _original(cur)
        if src is None:
            src = cur
        src_list.append(src)
        out_list.append(tr(src))
    obj.setProperty(src_prop, src_list)
    obj.setProperty(last_prop, out_list)
    return out_list


def _apply_combo(w):
    """QComboBox：逐项翻译（只精确命中词典，用户数据天然保持原文）。"""
    if w.property("localizedCategoryLabels"):
        return
    cur = [w.itemText(i) for i in range(w.count())]
    out = _put_list(w, cur, "i18n_items_src", "i18n_items_last")
    for i, text in enumerate(out):
        if w.itemText(i) != text:
            w.setItemText(i, text)


def _apply_list(w):
    """QListWidget：逐项翻译，不碰 item 的业务 data。"""
    cur = [w.item(i).text() for i in range(w.count())]
    out = _put_list(w, cur, "i18n_list_src", "i18n_list_last")
    for i, text in enumerate(out):
        item = w.item(i)
        if item is not None and item.text() != text:
            item.setText(text)


def _apply_tabs(w):
    """QTabWidget：翻译各页签标题。"""
    cur = [w.tabText(i) for i in range(w.count())]
    out = _put_list(w, cur, "i18n_tabs_src", "i18n_tabs_last")
    for i, text in enumerate(out):
        if w.tabText(i) != text:
            w.setTabText(i, text)


def _apply_headers(w):
    """QTreeWidget / QTableWidget：只翻表头，绝不碰单元格与节点内容。"""
    if w.property("drawingLanguageHeaders"):
        return
    if isinstance(w, QTreeWidget):
        hdr = w.headerItem()
        if hdr is None:
            return
        count = w.columnCount()
        cur = [hdr.text(i) for i in range(count)]
        out = _put_list(w, cur, "i18n_headers_src", "i18n_headers_last")
        if any(cur[i] != out[i] for i in range(count)):
            w.setHeaderLabels(out)
        return
    hdr = w.horizontalHeader()
    if hdr is None:
        return
    count = w.columnCount()
    cur = []
    for i in range(count):
        item = w.horizontalHeaderItem(i)
        cur.append(item.text() if item is not None else "")
    out = _put_list(w, cur, "i18n_headers_src", "i18n_headers_last")
    for i, text in enumerate(out):
        item = w.horizontalHeaderItem(i)
        if item is not None and item.text() != text:
            item.setText(text)


def _apply_action(act) -> None:
    """QAction：文本 / 工具提示 / 状态栏提示。"""
    if not isinstance(act, QAction):
        return
    for prefix, cur, setter in (
            ("i18n_act", act.text(), act.setText),
            ("i18n_act_tip", act.toolTip(), act.setToolTip),
            ("i18n_act_status", act.statusTip(), act.setStatusTip)):
        if cur == "":
            continue
        out = _put(act, cur, prefix)
        if cur != out:
            setter(out)


def _localize_standard_buttons(box) -> None:
    """统一 Qt 标准按钮文案；不覆盖“上传/跳过”等业务自定义按钮。"""
    if box is None:
        return
    for flag, zh_text, english_defaults in _STANDARD_BUTTON_ZH:
        try:
            if isinstance(box, QMessageBox):
                button = box.button(flag)
            else:
                button = box.button(flag) if box.standardButtons() & flag else None
        except (RuntimeError, TypeError, AttributeError):
            continue
        if button is None:
            continue
        src = button.property("i18n_standard_button_src")
        if not isinstance(src, str):
            src = button.text()
            button.setProperty("i18n_standard_button_src", src)
        normalized = src.replace("&", "").strip().lower()
        out = zh_text if _LANG == LANG_ZH and normalized in english_defaults else src
        if button.text() != out:
            button.setText(out)


def _apply_menu(menu) -> None:
    """QMenu：标题 + 全部动作（含子菜单，递归）。"""
    if not isinstance(menu, QMenu):
        return
    try:
        cur = menu.title()
        if cur:
            out = _put(menu, cur, "i18n_menu")
            if cur != out:
                menu.setTitle(out)
        for act in menu.actions():
            sub = act.menu()
            if sub is not None:
                _apply_menu(sub)
            else:
                _apply_action(act)
    except (RuntimeError, TypeError):
        return


def apply_widget(w) -> None:
    """翻译单个控件自身（幂等；不碰用户输入内容与业务数据）。"""
    if w is None:
        return
    try:
        if isinstance(w, QAction):
            _apply_action(w)
            return
        if not isinstance(w, QWidget):
            return
        if isinstance(w, QTreeWidget):
            _apply_headers(w)
        elif isinstance(w, QTableWidget):
            _apply_headers(w)
        elif isinstance(w, (QMessageBox, QDialogButtonBox)):
            _localize_standard_buttons(w)
        elif isinstance(w, QComboBox):
            _apply_combo(w)
        elif isinstance(w, QListWidget):
            _apply_list(w)
        elif isinstance(w, QTabWidget):
            _apply_tabs(w)
        elif isinstance(w, QGroupBox):
            out = _put(w, w.title(), "i18n_group")
            if w.title() != out:
                w.setTitle(out)
        elif isinstance(w, QLabel):
            out = _put(w, w.text(), "i18n_text")
            if w.text() != out:
                w.setText(out)
        elif isinstance(w, QAbstractButton):
            out = _put(w, w.text(), "i18n_btn")
            if w.text() != out:
                w.setText(out)
        elif isinstance(w, (QLineEdit, QPlainTextEdit, QTextEdit)):
            out = _put(w, w.placeholderText(), "i18n_placeholder")
            if w.placeholderText() != out:
                w.setPlaceholderText(out)
        elif isinstance(w, QMenu):
            _apply_menu(w)
        # 顶层窗口标题（子控件不参与，避免和无标题子控件冲突）
        if w.isWindow():
            cur = w.windowTitle()
            if cur:
                out = _put(w, cur, "i18n_title")
                if cur != out:
                    w.setWindowTitle(out)
        cur = w.toolTip()
        if cur:
            out = _put(w, cur, "i18n_tip")
            if cur != out:
                w.setToolTip(out)
    except (RuntimeError, TypeError, AttributeError):
        return


def _apply_actions_of(w) -> None:
    """翻译控件自身挂的全部动作（工具栏 / 菜单 / 窗口动作）。"""
    try:
        for act in w.actions():
            if act.menu() is not None:
                _apply_menu(act.menu())
            else:
                _apply_action(act)
    except (RuntimeError, TypeError, AttributeError):
        return


def _apply_tree(w) -> None:
    """翻译控件及其全部子控件（含菜单动作）。"""
    try:
        apply_widget(w)
        _apply_actions_of(w)
    except (RuntimeError, TypeError, AttributeError):
        pass
    try:
        children = w.findChildren(QWidget)
    except (RuntimeError, TypeError, AttributeError):
        children = []
    for child in children:
        try:
            apply_widget(child)
            _apply_actions_of(child)
        except (RuntimeError, TypeError, AttributeError):
            continue


def apply_tree(root=None) -> None:
    """翻译 root（QWidget）及其全部子控件；root 为空则作用于全部顶层窗口。"""
    global _BUSY
    app = QApplication.instance()
    if root is None:
        if app is None:
            return
        _BUSY = True
        try:
            for w in list(app.topLevelWidgets()):
                _apply_tree(w)
            for w in list(app.allWidgets()):
                if isinstance(w, QMenu):
                    _apply_menu(w)
        finally:
            _BUSY = False
        return
    if _BUSY:
        return
    _BUSY = True
    try:
        _apply_tree(root)
    finally:
        _BUSY = False


def retranslate_all() -> None:
    """切换语言后调用：全部顶层窗口 + 全部 QAction/QMenu 重新应用。"""
    global _BUSY
    app = QApplication.instance()
    if app is None or _BUSY:
        return
    _BUSY = True
    try:
        try:
            widgets = list(app.allWidgets())
        except (RuntimeError, TypeError):
            widgets = []
        for w in widgets:
            try:
                apply_widget(w)
                _apply_actions_of(w)
            except (RuntimeError, TypeError, AttributeError):
                continue
        for w in list(app.topLevelWidgets()):
            try:
                mb = w.menuBar()
            except (AttributeError, RuntimeError):
                continue
            if mb is not None:
                _apply_menu(mb)
    finally:
        _BUSY = False


class _LangFilter(QObject):
    """QApplication 级事件过滤器：控件 Show / Polish 时自动翻译。"""

    def eventFilter(self, obj, event):
        if _BUSY:
            return False
        try:
            etype = event.type()
            if etype in (QEvent.Type.Show, QEvent.Type.Polish):
                if isinstance(obj, QAction):
                    _apply_action(obj)
                elif isinstance(obj, QMenu):
                    _apply_menu(obj)
                elif isinstance(obj, QWidget):
                    if etype == QEvent.Type.Show and obj.isWindow():
                        apply_tree(obj)
                    else:
                        apply_widget(obj)
        except (RuntimeError, TypeError, AttributeError):
            pass
        return False


_FILTER = None   # 模块级持有引用，防止被 GC


def install(app) -> None:
    """安装全局事件过滤器（运行期新建的菜单 / 对话框 / 消息框也会被翻译）。"""
    global _FILTER
    if app is None or _FILTER is not None:
        return
    _sync_qt_language()
    try:
        _FILTER = _LangFilter(app)
        app.installEventFilter(_FILTER)
    except (RuntimeError, TypeError):
        _FILTER = None
