"""Project-local drawing translations and editable Excel exchange."""
import json
import re
from typing import NamedTuple
from xml.etree.ElementTree import ParseError


SETTINGS_KEY = "drawing_languages/v1"
CHINESE = "中文"
CATEGORIES = {"schematic": "原理图", "harness": "线束图"}
SOURCE_COLUMN = "原文"
PAGE_COLUMN = "所在图纸"
TERM_COLUMN = "翻译词条"


def _description_and_suffix(text):
    """Separate a descriptive label from its trailing identifier."""
    def has_description(value):
        if re.fullmatch(r"[A-Z0-9]+(?:[-‐‑–./_:][A-Z0-9]+)*", value):
            return False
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


_IDENTIFIER_PREFIX = re.compile(
    r"^(\s*[A-Za-z]*\d+[A-Za-z0-9]*(?:[-‐‑–./_:][A-Za-z0-9]+)*"
    r"[\s\-‐‑–./_:：·]*)")
_CONNECTOR_MODEL = re.compile(r"\s*(?:（[^（）]+）|\([^()]+\))\s*$")


class DrawingText(NamedTuple):
    source: str
    connector_title: bool


def translation_parts(text):
    """Separate translation text from identifiers preserved on the drawing."""
    match = _IDENTIFIER_PREFIX.match(text)
    prefix = match.group() if match else ""
    remaining = text[len(prefix):]
    body = remaining.rstrip()
    stripped = body.lstrip()
    source, suffix = _description_and_suffix(stripped)
    return prefix + body[:len(body) - len(stripped)], source, suffix + remaining[len(body):]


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
        if (not name or len(name) > 60 or name in (SOURCE_COLUMN, PAGE_COLUMN, TERM_COLUMN)
                or name.casefold() in {item.casefold() for item in self.names}):
            raise ValueError("请输入不同于已有列名的语言名称（最多 60 字）。")
        self._save(self.active, {**self.translations, name: {}})

    def select(self, name):
        if name in self.names and name != self.active:
            self._save(name, self.translations)

    def translate(self, category, source, *, connector_title=False):
        text = str(source) if source is not None else ""
        if self.active == CHINESE or category not in CATEGORIES:
            return text
        translated = self.translated_text(category, text, self.active, connector_title=connector_title)
        if translated is not None:
            return translated
        model = _CONNECTOR_MODEL.search(text) if connector_title else None
        label = text[:model.start()] if model else text
        if not translation_parts(label)[1]:
            return text
        return model.group().lstrip() if model else ""

    def translated_text(self, category, text, language, *, connector_title=False):
        """Return the full rendered label only when a saved translation exists."""
        model = _CONNECTOR_MODEL.search(text) if connector_title else None
        label = text[:model.start()] if model else text
        model_suffix = model.group() if model else ""
        prefix, source, suffix = translation_parts(label)
        if not source:
            return None
        entries = self.translations.get(language, {}).get(category, {})
        if source in entries:
            translation = entries[source]
            return prefix + translation + suffix + model_suffix if translation else None
        old_source, old_suffix = _description_and_suffix(label)
        old_translation = entries.get(old_source)
        return old_translation + old_suffix + model_suffix if old_translation else None

    def export_xlsx(self, path, *, pages=None, page_cabinets=None, include_all=False,
                    report=None, run_bg=None):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
        from .i18n import tr

        book = Workbook()
        book.remove(book.active)
        names = self.names[1:]
        drawings = self.collect_pages(pages=pages, include_all=include_all)
        if not drawings:
            raise ValueError(tr("当前项目没有可导出的图纸。"))
        page_cabinets = page_cabinets or {}
        alignment = Alignment(vertical="top", wrap_text=True)
        count = 0
        used_titles = set()
        for number, ((category, page_id), (page_name, entries)) in enumerate(drawings.items()):
            if report:
                report(10 + 70 * number // len(drawings), f"正在生成工作表 {number + 1}/{len(drawings)}…")
            cabinet = page_cabinets.get(page_id, "") if category == "schematic" else ""
            page_label = " / ".join(filter(None, (cabinet, page_name)))
            title = "-".join(filter(None, (CATEGORIES[category], cabinet, page_name)))
            title = re.sub(r"[:\\/？?*\[\]\x00-\x1f]", "-", title).strip("'")
            candidate = title[:31].rstrip("'")
            index = 2
            while candidate.casefold() in used_titles:
                suffix = f"-{index}"
                candidate = title[:31 - len(suffix)] + suffix
                index += 1
            used_titles.add(candidate.casefold())
            sheet = book.create_sheet(candidate)
            sheet.freeze_panes = "B2"
            metadata = (TERM_COLUMN,) if include_all else ()
            sheet.append((SOURCE_COLUMN, *names, *metadata, PAGE_COLUMN))
            if include_all:
                for raw, entry in entries.items():
                    values = tuple(
                        self.translated_text(category, raw, name, connector_title=entry.connector_title) or ""
                        if entry.source else "" for name in names)
                    sheet.append((raw, *values, entry.source, page_label))
            else:
                sources = dict.fromkeys(entry.source for entry in entries.values() if entry.source)
                for source in sources:
                    values = tuple(self.translations[name].get(category, {}).get(source, "")
                                   for name in names)
                    sheet.append((source, *values, page_label))
            count += sheet.max_row - 1
            for row in sheet.iter_rows():
                for cell in row:
                    cell.data_type = "s"
                    cell.alignment = alignment
            for cell in sheet[1]:
                cell.font = Font(bold=True)
                sheet.column_dimensions[cell.column_letter].width = 60 if cell.column == 1 else 45
            sheet.auto_filter.ref = sheet.dimensions
        if report:
            report(85, "正在保存 Excel…")
        if run_bg:
            run_bg(lambda: book.save(path))
        else:
            book.save(path)
        return count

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
            imported = {}
            drawing_sheets = [(category, title) for title in book.sheetnames
                              for category, label in CATEGORIES.items()
                              if title == label or title.startswith(label + "-")]
            if not drawing_sheets:
                raise ValueError(trf("请使用本软件导出的图纸文字表。"))
            for category, label in drawing_sheets:
                sheet_sources = set()
                row_iter = book[label].iter_rows()
                headers = tuple(cell.value for cell in next(row_iter, ()))
                if not headers or headers[0] != SOURCE_COLUMN:
                    raise ValueError(trf("「{sheet}」工作表第一列必须是「原文」。", sheet=label))
                term_index = headers.index(TERM_COLUMN) if TERM_COLUMN in headers else None
                columns = [(index, name) for index, name in enumerate(headers[1:], 1)
                           if name and name not in (PAGE_COLUMN, TERM_COLUMN)]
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
                    if raw in sheet_sources:
                        raise ValueError(trf("「{sheet}」第 {n} 行的原文重复。", **location))
                    sheet_sources.add(raw)
                    source = str(raw)
                    prefix, suffix = "", ""
                    if term_index is not None:
                        term = row[term_index] if term_index < len(row) else None
                        if not term:
                            continue
                        prefix, source, suffix = str(raw).partition(str(term))
                        if not source:
                            raise ValueError(trf("「{sheet}」第 {n} 行的翻译词条与原文不匹配。", **location))
                    for index, name in columns:
                        value = row[index] if index < len(row) else None
                        if index < len(cells) and cells[index].data_type == "f":
                            raise ValueError(trf("「{sheet}」第 {n} 行包含公式，请填写文字。", **location))
                        text = str(value) if value is not None else ""
                        if term_index is not None and text.startswith(prefix) and text.endswith(suffix):
                            text = text[len(prefix):len(text) - len(suffix)]
                        key = name, category, source
                        if text.strip():
                            previous = imported.get(key)
                            if previous and previous != text:
                                raise ValueError(trf("「{sheet}」第 {n} 行的译文与其他图纸冲突。", **location))
                            imported[key] = text
                        else:
                            imported.setdefault(key, "")
            filled = {key for key, text in imported.items() if text}
            if not filled:
                raise ValueError(trf("此工作簿没有填写译文。请选择已填写译文的图纸文字表。"))
            for (name, category, source), text in imported.items():
                entries = translations[name].setdefault(category, {})
                if text:
                    entries[source] = text
                elif source in entries:
                    if live_sources is None:
                        live_sources = self.collect()
                    if source in live_sources[category]:
                        del entries[source]
            imported_languages = {name for name, _category, _source in filled}
            active = next(iter(imported_languages)) if len(imported_languages) == 1 else self.active
            self._save(active, translations)
            return len(filled)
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
        groups = {category: {} for category in CATEGORIES}
        for (category, _page_id), (name, entries) in self.collect_pages(pages=pages, harness=harness).items():
            for source in dict.fromkeys(entry.source for entry in entries.values()):
                if source:
                    locations = groups[category].setdefault(source, [])
                    if name and name not in locations:
                        locations.append(name)
        return groups

    def collect_pages(self, *, pages=None, harness=None, include_all=False):
        from .canvas import CrossBlockItem, SchematicScene, WireItem, device_drawing_texts
        from .db import PARTS_DOC_FOLDER
        from .harness_window import (HarnessWindow, _CardTable, _HarnessCanvas,
                                     _connector_rows, _harness_connector, _segment_length_text)

        drawings = {}

        def add(*values, translatable=True, connector_title=False):
            if not translatable and not include_all:
                return
            for value in values:
                if isinstance(value, str) and value.strip():
                    model = _CONNECTOR_MODEL.search(value) if connector_title else None
                    label = value[:model.start()] if model else value
                    source = translation_parts(label)[1]
                    if source and (translatable or include_all):
                        if translatable or value not in entries:
                            entries[value] = DrawingText(source if translatable else "", connector_title)

        if pages is None:
            pages = self.db.list_pages()
        folders = self.db.list_folders()
        excluded = {folder["id"] for folder in folders
                    if folder.get("kind") in ("part", "parts_doc")
                    or folder.get("name") == PARTS_DOC_FOLDER}
        while True:
            children = {folder["id"] for folder in folders if folder.get("parent_id") in excluded}
            if children <= excluded:
                break
            excluded.update(children)
        pages = [page for page in pages if page.get("folder_id") not in excluded]
        for page in pages:
            page_name = str(page.get("name") or "")
            entries = {}
            drawings["schematic", page["id"]] = (page_name, entries)
            dividers = self.db.list_page_dividers(page["id"])
            if dividers:
                add("柜内", "柜外")
            for divider in dividers:
                add(divider.get("cabinet_name"), divider.get("label"))
            devices = []
            for item in page.get("elements") or []:
                if item.get("type") == "text_note":
                    add(item.get("text"))
                elif item.get("type") == "cross_block":
                    block = CrossBlockItem(dict(item))
                    if block.show_name():
                        add(block.block_name)
                    add(block.spec_text())
                    if include_all:
                        hidden = block.hidden_pins()
                        add(*(block.label_text(index)
                              for index, _ in enumerate(block.point_local_positions())
                              if f"P{index + 1}" not in hidden), translatable=False)
                    if include_all and item.get("show_pin_remarks"):
                        _table, cells = block.pin_remark_table()
                        add(*(cell[1] for cell in cells), translatable=False)
                elif item.get("part_id") is not None:
                    devices.append(item)
                    for note in SchematicScene._element_xref_notes(item):
                        add(note.get("text"))
            if devices:
                raw = (lambda text: add(text, translatable=False)) if include_all else None
                add(*device_drawing_texts(self.db, devices, untranslated=raw))
            for wire in page.get("wires") or []:
                if wire.get("aux_base"):
                    continue
                add(wire.get("cross_ref"), translatable=False)
                if wire.get("annot_marks"):
                    item = WireItem(dict(wire))
                    if item._annot_positions():
                        lines = item._annotation_lines()
                        add(*lines[:1], translatable=False)
                        add(*lines[1:])

        if harness is None:
            harness = _read_json(self.db.get_setting("harness_state"))
        wire_map = None
        for number, sheet in enumerate(harness.get("harnesses") or ([harness] if harness else []), 1):
            page_name = str(sheet.get("name") or sheet.get("title") or f"线束图 {number}")
            entries = {}
            drawings["harness", sheet.get("id") or number] = (page_name, entries)
            for card in sheet.get("cards") or []:
                connector = _harness_connector(self.db, card.get("part_id"), card.get("connector_id"))
                if connector is not None:
                    title, pins = connector
                    if wire_map is None:
                        components = HarnessWindow._net_components_for_pages(pages)
                        wire_map = HarnessWindow._wire_map_for_components(components)
                    add(title, connector_title=True)
                    add(*(header for field, header in enumerate(_CardTable.HEADERS)
                                           if field != _CardTable.WIRE_NUMBER_COLUMN))
                    add(_CardTable.HEADERS[_CardTable.WIRE_NUMBER_COLUMN], translatable=False)
                    for pin, wire, width, color, _, _ in _connector_rows(
                            card.get("part_id"), card.get("connector_id"), pins, wire_map):
                        add(pin, wire, translatable=False)
                        add(width, color)
            for item in sheet.get("texts") or []:
                add(item.get("text"))
            for cable in sheet.get("bundles") or []:
                add(str(cable.get("label") or "").strip())
                segments = _HarnessCanvas.bundle_segments(cable)
                for segment, (_, midpoint, length) in enumerate(segments):
                    if midpoint is not None and not _HarnessCanvas._seg_len_hidden(cable, segment):
                        if len(segments) == 1 and not cable.get("seg_lengths"):
                            length = cable.get("length")
                        add(_segment_length_text(length))
                for end in ("anchor_start", "anchor_end"):
                    anchor = cable.get(end) or {}
                    add(str(anchor.get("note") or "").strip())
                for note in cable.get("break_notes") or []:
                    if isinstance(note, dict):
                        add(str(note.get("label") or "").strip())
                extra_notes = cable.get("extra_conn_notes")
                if isinstance(extra_notes, dict):
                    for note in extra_notes.values():
                        if isinstance(note, dict):
                            add(str(note.get("label") or "").strip())
        return drawings


def for_project(db):
    """Share the current settings across windows for the same open project."""
    if db is None:
        return None
    if not hasattr(db, "drawing_languages"):
        db.drawing_languages = DrawingLanguages(db)
    return db.drawing_languages


def display(owner, category, text, *, connector_title=False):
    languages = getattr(owner, "drawing_languages", None)
    if languages is not None:
        return languages.translate(category, text, connector_title=connector_title)
    return str(text) if text is not None else ""
