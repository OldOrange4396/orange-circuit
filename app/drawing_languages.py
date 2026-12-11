"""Project-local drawing translations and editable Excel exchange."""
import json
import re
from xml.etree.ElementTree import ParseError


SETTINGS_KEY = "drawing_languages/v1"
CHINESE = "中文"
CATEGORIES = {"schematic": "原理图", "harness": "线束图"}
SOURCE_COLUMN = "原文"
PAGE_COLUMN = "所在图纸"


def translation_parts(text):
    """Return the translatable text and any unchanged identifier suffix."""
    def has_description(value):
        if any(ch.isalpha() and not ch.isascii() for ch in value):
            return True
        words = re.findall(r"(?<![A-Za-z0-9])[A-Za-z]+(?![A-Za-z0-9])", value)
        return (any(len(word) >= 3 and not word.isupper() for word in words)
                or sum(len(word) >= 2 for word in words) >= 2)

    match = re.fullmatch(r"(.+?)([-‐‑–](?:[A-Za-z0-9]+[-‐‑–])*[A-Za-z0-9]+)", text)
    if match:
        source, suffix = match.groups()
        token = suffix[1:]
        if has_description(source) and (not source.isascii() or token.isupper()
                                        or any(ch.isdigit() for ch in token) or len(token) == 1):
            return source, suffix
    return (text, "") if has_description(text) else ("", "")


def _read_json(value):
    try:
        result = json.loads(value or "{}")
    except (ValueError, TypeError):
        return {}
    return result if isinstance(result, dict) else {}


class DrawingLanguages:
    def __init__(self, db):
        self.db = db
        data = _read_json(db.get_setting(SETTINGS_KEY))
        self.translations = data.get("translations") or {}
        self.active = data.get("active", CHINESE)
        if self.active not in self.names:
            self.active = CHINESE

    @property
    def names(self):
        return (CHINESE, *self.translations)

    def _save(self, active, translations):
        self.db.set_setting(SETTINGS_KEY, json.dumps(
            {"active": active, "translations": translations}, ensure_ascii=False))
        self.active, self.translations = active, translations

    def add(self, name):
        name = name.strip()
        if (not name or len(name) > 60 or name in (SOURCE_COLUMN, PAGE_COLUMN)
                or name.casefold() in {item.casefold() for item in self.names}):
            raise ValueError("请输入不同于已有列名的语言名称（最多 60 字）。")
        self._save(self.active, {**self.translations, name: {}})

    def select(self, name):
        if name in self.names and name != self.active:
            self._save(name, self.translations)

    def translate(self, category, source):
        text = str(source) if source is not None else ""
        if self.active == CHINESE or category not in CATEGORIES:
            return text
        source, suffix = translation_parts(text)
        if not source:
            return text
        translated = self.translations.get(self.active, {}).get(category, {}).get(source, "")
        return translated + suffix if translated else ""

    def export_xlsx(self, path):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font

        book = Workbook()
        names = self.names[1:]
        rows = self.collect()
        alignment = Alignment(vertical="top", wrap_text=True)
        for index, (category, label) in enumerate(CATEGORIES.items()):
            sheet = book.active if index == 0 else book.create_sheet()
            sheet.title = label
            sheet.freeze_panes = "B2"
            sheet.append((SOURCE_COLUMN, *names, PAGE_COLUMN))
            for source in rows[category]:
                sheet.append((source, *(self.translations[name].get(category, {}).get(source, "")
                                        for name in names), " / ".join(rows[category][source])))
            for row in sheet.iter_rows():
                for cell in row:
                    cell.data_type = "s"
                    cell.alignment = alignment
            for cell in sheet[1]:
                cell.font = Font(bold=True)
                sheet.column_dimensions[cell.column_letter].width = 60 if cell.column == 1 else 45
            sheet.auto_filter.ref = sheet.dimensions
        book.save(path)
        return sum(map(len, rows.values()))

    def import_xlsx(self, path):
        from copy import deepcopy
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException
        from .i18n import trf

        try:
            book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
        except (InvalidFileException, ParseError) as error:
            raise ValueError("无法读取图纸语言表，请选择有效的 Excel 工作簿。") from error
        try:
            translations = deepcopy(self.translations)
            live_sources = None
            seen = set()
            for category, label in CATEGORIES.items():
                if label not in book.sheetnames:
                    raise ValueError("请使用包含「原理图」和「线束图」工作表的新版本导出表。")
                row_iter = book[label].iter_rows()
                headers = tuple(cell.value for cell in next(row_iter, ()))
                if not headers or headers[0] != SOURCE_COLUMN:
                    raise ValueError(trf("「{sheet}」工作表第一列必须是「原文」。", sheet=label))
                columns = [(index, name) for index, name in enumerate(headers[1:], 1) if name and name != PAGE_COLUMN]
                if (not columns or len({name for _, name in columns}) != len(columns)
                        or any(name not in self.translations for _, name in columns)):
                    raise ValueError("语言列必须对应项目中已新增的语言，且不能重名。")
                for row_no, cells in enumerate(row_iter, 2):
                    row = tuple(cell.value for cell in cells)
                    if not any(value is not None for value in row):
                        continue
                    location = {"sheet": label, "n": row_no}
                    raw = row[0]
                    if raw is None or not str(raw).strip() or cells[0].data_type == "f":
                        raise ValueError(trf("「{sheet}」第 {n} 行的原文无效。", **location))
                    source = str(raw)
                    if (category, source) in seen:
                        raise ValueError(trf("「{sheet}」第 {n} 行的原文重复。", **location))
                    seen.add((category, source))
                    for index, name in columns:
                        value = row[index] if index < len(row) else None
                        if index < len(cells) and cells[index].data_type == "f":
                            raise ValueError(trf("「{sheet}」第 {n} 行包含公式，请填写文字。", **location))
                        entries = translations[name].setdefault(category, {})
                        if value is None or not str(value).strip():
                            if source in entries:
                                if live_sources is None:
                                    live_sources = self.collect()
                                # An old workbook can still contain a row deleted from the drawing.
                                if source in live_sources[category]:
                                    del entries[source]
                        else:
                            entries[source] = str(value)
            self._save(self.active, translations)
            return len(seen)
        except ParseError as error:
            raise ValueError("无法读取图纸语言表，请选择有效的 Excel 工作簿。") from error
        finally:
            book.close()

    def set_translation(self, category, source, language, text):
        entries = self.translations[language].setdefault(category, {})
        if text.strip():
            entries[source] = text
        else:
            entries.pop(source, None)
        self._save(self.active, self.translations)

    def collect(self, *, pages=None, harness=None):
        from .canvas import CrossBlockItem, SchematicScene, WireItem, device_drawing_texts
        from .harness_window import (HarnessWindow, _CardTable, _HarnessCanvas,
                                     _connector_rows, _harness_connector, _segment_length_text)

        groups = {category: {} for category in CATEGORIES}

        page_name = ""
        def add(category, *values):
            for value in values:
                if isinstance(value, str) and value.strip():
                    source, _suffix = translation_parts(value)
                    if source:
                        locations = groups[category].setdefault(source, [])
                        if page_name and page_name not in locations:
                            locations.append(page_name)

        if pages is None:
            pages = self.db.list_pages()
        for page in pages:
            page_name = str(page.get("name") or "")
            dividers = self.db.list_page_dividers(page["id"])
            if dividers:
                add("schematic", "柜内", "柜外")
            for divider in dividers:
                add("schematic", divider.get("cabinet_name"), divider.get("label"))
            devices = []
            for item in page.get("elements") or []:
                if item.get("type") == "text_note":
                    add("schematic", item.get("text"))
                elif item.get("type") == "cross_block":
                    block = CrossBlockItem(dict(item))
                    if block.show_name():
                        add("schematic", block.block_name)
                    add("schematic", block.spec_text())
                elif item.get("part_id") is not None:
                    devices.append(item)
                    for note in SchematicScene._element_xref_notes(item):
                        add("schematic", note.get("text"))
            if devices:
                add("schematic", *device_drawing_texts(self.db, devices))
            for wire in page.get("wires") or []:
                if wire.get("aux_base"):
                    continue
                if wire.get("annot_marks"):
                    item = WireItem(dict(wire))
                    if item._annot_positions():
                        add("schematic", *item._annotation_lines()[1:])

        if harness is None:
            harness = _read_json(self.db.get_setting("harness_state"))
        wire_map = None
        for number, sheet in enumerate(harness.get("harnesses") or ([harness] if harness else []), 1):
            page_name = str(sheet.get("name") or sheet.get("title") or f"线束图 {number}")
            for card in sheet.get("cards") or []:
                connector = _harness_connector(self.db, card.get("part_id"), card.get("connector_id"))
                if connector is not None:
                    title, pins = connector
                    if wire_map is None:
                        components = HarnessWindow._net_components_for_pages(pages)
                        wire_map = HarnessWindow._wire_map_for_components(components)
                    add("harness", title, *(header for field, header in enumerate(_CardTable.HEADERS)
                                           if field != _CardTable.WIRE_NUMBER_COLUMN))
                    for _, _, width, color, _, _ in _connector_rows(
                            card.get("part_id"), card.get("connector_id"), pins, wire_map):
                        add("harness", width, color)
            for item in sheet.get("texts") or []:
                add("harness", item.get("text"))
            for cable in sheet.get("bundles") or []:
                add("harness", str(cable.get("label") or "").strip())
                segments = _HarnessCanvas.bundle_segments(cable)
                for segment, (_, midpoint, length) in enumerate(segments):
                    if midpoint is not None and not _HarnessCanvas._seg_len_hidden(cable, segment):
                        if len(segments) == 1 and not cable.get("seg_lengths"):
                            length = cable.get("length")
                        add("harness", _segment_length_text(length))
                for end in ("anchor_start", "anchor_end"):
                    anchor = cable.get(end) or {}
                    add("harness", str(anchor.get("note") or "").strip())
                for note in cable.get("break_notes") or []:
                    if isinstance(note, dict):
                        add("harness", str(note.get("label") or "").strip())
                extra_notes = cable.get("extra_conn_notes")
                if isinstance(extra_notes, dict):
                    for note in extra_notes.values():
                        if isinstance(note, dict):
                            add("harness", str(note.get("label") or "").strip())
        return groups


def for_project(db):
    """Share the current settings across windows for the same open project."""
    if db is None:
        return None
    if not hasattr(db, "drawing_languages"):
        db.drawing_languages = DrawingLanguages(db)
    return db.drawing_languages


def display(owner, category, text):
    languages = getattr(owner, "drawing_languages", None)
    if languages is not None:
        return languages.translate(category, text)
    return str(text) if text is not None else ""
