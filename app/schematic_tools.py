"""原理图辅助工具：跨页交叉引用索引、BOM 导出、查找元件。

本模块只放纯数据逻辑与轻量对话框，UI 入口仍由 main_window 统一提供，
避免在画布/主窗口里再复制一套平行实现。
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from typing import Any, Callable, Iterable

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QMessageBox,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from . import i18n
from .db import (CATEGORY_NAMES, MOUNT_NAMES, connector_remark_key, decode_point_remarks,
                 point_remark_key, resolve_variant, terminal_pin_label, terminal_sequence)

# 页面元素类型：非元件图形，不参与交叉引用 / BOM
_NON_PART_TYPES = {"cross_block", "text_note", "shape", "image", "xref_note"}

def _json_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value:
        try:
            data = json.loads(value)
            return data if isinstance(data, list) else []
        except (ValueError, TypeError, json.JSONDecodeError):
            return []
    return []


def element_pins(element: dict, device: dict | None, part: dict | None = None):
    """返回该元件实例可见的引脚 [{id,label,model,connector_id}]。"""
    dev = device or {}
    connectors = list(dev.get("connectors") or [])
    connector_id = element.get("connector_id")
    if connector_id is None and part:
        connector_id = part.get("connector_id")
    if connector_id is not None:
        connectors = [c for c in connectors if c.get("id") == connector_id]
    pins = []
    for c in connectors:
        for p in (c.get("pins") or []):
            pid = p.get("id")
            label = p.get("number")
            if label is None or str(label) == "":
                label = p.get("name") or ""
            pins.append({
                "id": pid, "label": str(label),
                "model": c.get("model") or "", "connector_id": c.get("id"),
            })
    wanted = _json_list(element.get("pins_shown"))
    if wanted:
        wanted_set = {str(x) for x in wanted}
        pins = [p for p in pins if p.get("id") is not None and str(p["id"]) in wanted_set]
    return pins


def _component_key(element: dict) -> str:
    pid = element.get("part_id")
    if pid is not None:
        return f"part:{pid}"
    return f"uid:{element.get('uid') or id(element)}"


def collect_occurrences(pages: Iterable[dict], parts: dict,
                        context_fn: Callable | None = None) -> list[dict]:
    """扫描全部页面元素，生成元件实例列表。

    context_fn(part_id) -> (part, device_full)；用于补齐插头型号与引脚。
    """
    out = []
    for page in pages or []:
        page_id = page.get("id")
        page_name = page.get("name") or ""
        for el in (page.get("elements") or []):
            if not isinstance(el, dict) or el.get("type") in _NON_PART_TYPES:
                continue
            pid = el.get("part_id")
            part = (parts or {}).get(pid) or {}
            dev = None
            if context_fn is not None and pid is not None:
                try:
                    _p, dev = context_fn(pid)
                except Exception:
                    dev = None
            el = dict(el)
            connector_id = el.get("connector_id")
            if connector_id is None:
                connector_id = part.get("connector_id")
            models = []
            if dev:
                for c in (dev.get("connectors") or []):
                    if connector_id is None or c.get("id") == connector_id:
                        models.append(c.get("model") or "")
            else:
                models.append(part.get("conn_model") or "")
            tag = str(el.get("tag") or "").strip()
            identifier = tag or str(part.get("name") or "").strip() or f"#{el.get('uid')}"
            pin_list = element_pins(el, dev, part) if dev else []
            # 交叉引用命名所需的符号类型与序号：与图纸 DeviceItem 同一判定源
            conns = list((dev or {}).get("connectors") or [])
            conn = None
            if connector_id is not None:
                conn = next((c for c in conns if c.get("id") == connector_id), None)
            elif len(conns) == 1:
                conn = conns[0]
            conn = conn or {}
            model = str(conn.get("model") or "")
            # 交叉引用里的“插头序号”：优先 plug_no；历史数据为空时按该连接器
            # 在设备插头列表中的 1 基顺序号补齐，绝不回退到型号（型号是零件端插头型号）。
            plug_no = str(conn.get("plug_no") or "").strip()
            if not plug_no and conn:
                try:
                    plug_no = str(conns.index(conn) + 1)
                except ValueError:
                    plug_no = "1"
            # 端子号与 device_dialog._term_seq_value 一致：纯数字型号优先
            term_no = (model if re.fullmatch(r"\s*\d+(?:\s*-\s*\d+)?\s*", model)
                       else (plug_no or model or "1"))
            variant = resolve_variant(
                (dev or {}).get("category") or part.get("category") or "",
                (dev or {}).get("symbol_variant") or "auto")
            occ = {
                "uid": el.get("uid"), "page_id": page_id, "page_name": page_name,
                "x": el.get("x", 0), "y": el.get("y", 0),
                "part_id": pid, "part": part, "element": el,
                "tag": tag, "identifier": identifier,
                "name": part.get("name") or "",
                "device_name": part.get("device_name") or "",
                "part_number": part.get("part_number") or "",
                "category": part.get("category") or "",
                "conn_model": " / ".join(m for m in models if m),
                "connector_id": connector_id,
                "pins": pin_list,
                "pin_labels": [p.get("label") for p in pin_list if p.get("label")],
                "variant": variant,
                "plug_no": plug_no,
                "term_no": term_no,
                "component_key": _component_key(el),
                "placed": True,
            }
            out.append(occ)
    return out


def cross_ref_token(occ: dict) -> str:
    """交叉引用显示的符号名称（按符号变体区分）。

    多页符号：元件名称-插头序号-引脚序号；
    端子排：元件名称-端子序号-点位序号；
    分离符号：元件名称-插头序号；
    单体元件：不做交叉引用（返回空串，同时不能作为交叉引用目标）。
    """
    variant = str(occ.get("variant") or "simple")
    if variant == "simple":
        return ""
    name = (str(occ.get("name") or "").strip()
            or str(occ.get("identifier") or "").strip())
    if not name:
        return ""
    pins = [str(p).strip() for p in (occ.get("pin_labels") or []) if str(p).strip()]
    pin_text = "/".join(pins)
    if variant == "multipage":
        seg = str(occ.get("plug_no") or "").strip()
        return "-".join(x for x in (name, seg, pin_text) if x)
    if variant == "terminal":
        seg = str(occ.get("term_no") or "").strip()
        return "-".join(x for x in (name, seg, pin_text) if x)
    if variant == "split":
        seg = str(occ.get("plug_no") or "").strip()
        return "-".join(x for x in (name, seg) if x)
    return ""


def build_cross_ref_index(occurrences: Iterable[dict]) -> dict[str, list[dict]]:
    """cross-ref 索引：同一零部件（或同一标识）的全部出现处。

    单体元件（simple）不参与交叉引用，既不能作为目标，也不显示其它出现处。
    """
    index: dict[str, list[dict]] = defaultdict(list)
    for occ in occurrences:
        if not cross_ref_token(occ):
            continue
        index[occ.get("component_key") or ""].append(occ)
    return dict(index)


def cross_ref_others(index: dict, occ: dict) -> list[dict]:
    key = occ.get("component_key") or ""
    return [o for o in (index.get(key) or []) if o.get("uid") != occ.get("uid")]


def cross_ref_label(index: dict, occ: dict) -> str:
    """元件旁的交叉引用短标注：符号名称 + 其它出现处所在的图纸页。"""
    token = cross_ref_token(occ)
    if not token:
        return ""
    others = cross_ref_others(index, occ)
    pages = []
    for o in others:
        name = o.get("page_name") or ""
        if name and name not in pages:
            pages.append(name)
    if not pages:
        return ""
    return f"{token} → " + "、".join(pages)


def _bom_pin_remarks(part, connectors):
    lines = []
    remarks = decode_point_remarks(part.get("pin_remarks"))
    if not remarks:
        return "\n".join(lines)
    terminal = part.get("category") == "terminal"
    for index, connector in enumerate(connectors, 1):
        cid = connector.get("id")
        title = str(connector.get("plug_no") or connector.get("model") or index).strip()
        if text := remarks.get(connector_remark_key(cid)):
            lines.append(f"{title}：{text.strip()}")
        for ordinal, pin in enumerate(connector.get("pins") or (), 1):
            if text := remarks.get(point_remark_key(cid, pin["id"])):
                label = (terminal_pin_label(terminal_sequence(connector, index), pin) if terminal
                         else f"{title}-{pin.get('number') or ordinal}")
                lines.append(f"{label}：{text.strip()}")
    return "\n".join(lines)


def build_bom_rows(parts: Iterable[dict], occurrences: Iterable[dict], *,
                   connectors_for=None, remark_connectors_for=None, by_cabinet=False) -> list[dict]:
    """生成 BOM；端子排按项目元件分别列出，其余按库零件与安装区域汇总。"""
    occs = list(occurrences or [])
    by_part: dict[Any, list[dict]] = defaultdict(list)
    for o in occs:
        by_part[o.get("part_id")].append(o)
    merged: dict[tuple, dict] = {}
    order: list[tuple] = []
    for part in parts or []:
        pid = part.get("id")
        group = by_part.get(pid) or []
        pages = list(dict.fromkeys(o["page_name"] for o in group if o.get("page_name")))
        model = str(part.get("part_number") or "").strip()
        device_name = str(part.get("device_name") or "").strip()
        part_name = str(part.get("name") or "").strip()
        part_names = [part_name] if part_name else []
        category = str(part.get("category") or "")
        category_name = CATEGORY_NAMES.get(category, "")
        subcategory = str(part.get("subcategory") or "")
        categories = [name.strip() for name in subcategory.split("/") if name.strip()]
        type_name = " - ".join(name for name in (category_name, *categories) if name)
        if device_name in categories:
            categories = categories[:categories.index(device_name)]
        part_type = " - ".join(name for name in (category_name, *categories) if name)
        mounting = str(part.get("mounting") or "cabinet")
        cabinet_body = (part.get("kind") == "cabinet" and part.get("cabinet_id") is not None
                        and part.get("link_cabinet_id") == part.get("cabinet_id"))
        unit = str(part.get("unit") or "个")
        try:
            qty = int(part.get("quantity") or 1)
        except (TypeError, ValueError):
            qty = 1
        # 柜内/柜外分开统计，避免同型号跨柜组合并到一行
        connectors = list(connectors_for(part) if connectors_for else part.get("connectors") or ())
        remark_connectors = remark_connectors_for(part) if remark_connectors_for else connectors
        project_remark = str(part.get("remark") or "").strip()
        pin_remarks = _bom_pin_remarks(part, remark_connectors)
        remark = "\n".join(text for text in (project_remark, pin_remarks) if text)
        connector_counts = {}
        for connector in connectors:
            plug_model = str(connector.get("model_wire") or "").strip()
            if plug_model:
                connector_counts[plug_model] = connector_counts.get(plug_model, 0) + 1
        # 保留已有汇总规则，包括只有设备库备注不同的零部件。
        grouping_remark = project_remark or str(part.get("library_remark") or "").strip()
        key = (device_name, model, type_name, mounting, remark, grouping_remark,
               tuple(sorted(connector_counts.items())),
               part.get("cabinet_id") if by_cabinet else None,
               cabinet_body if by_cabinet else False,
               pid if category == "terminal" else None)
        if key not in merged:
            merged[key] = {
                "device_name": device_name,
                "name": "、".join(part_names),
                "model": model, "type_name": type_name,
                "part_type": part_type,
                "mount": mounting,
                "mount_name": MOUNT_NAMES.get(mounting, MOUNT_NAMES["cabinet"]),
                "qty": qty, "unit": unit,
                "remark": remark,
                "pages": "、".join(pages),
                "connector_counts": connector_counts,
            }
            if by_cabinet:
                merged[key]["cabinet_id"] = part.get("cabinet_id")
                merged[key]["cabinet_name"] = part.get("cabinet_name")
                merged[key]["cabinet_body"] = cabinet_body
            order.append(key)
        else:
            row = merged[key]
            row["qty"] += qty
            for item_name in part_names:
                existing = [x for x in row["name"].split("、") if x]
                if item_name and item_name not in existing:
                    row["name"] = "、".join(existing + [item_name])
            if pages:
                existing_pages = [x for x in row["pages"].split("、") if x]
                row["pages"] = "、".join(existing_pages
                                          + [x for x in pages if x not in existing_pages])
    rows = [dict(merged[key]) for key in order]
    # 柜内优先，同组保持原有顺序（排序稳定）
    rows.sort(key=lambda r: 0 if r.get("mount") == "cabinet" else 1)
    for i, row in enumerate(rows, 1):
        row["seq"] = i
    return rows


BOM_HEADER = ["序号", "元件名称", "零部件名称", "零部件型号", "零部件类型",
              "数量", "单位", "线束端插件型号", "元件单价", "单套插头价格", "所在图纸页", "元件备注"]
# 各柜工作表共用的 Excel 列宽，按原理图 BOM 参考排版设置。
BOM_COLUMN_WIDTHS = (6.3, 34.7, 17.6, 15.3, 18.7, 6.1, 6.1, 16.4, 8.4, 10.7, 9.6, 41.6)
CSV_BOM_HEADER = ["序号", "元件名称", "零部件名称", "元件型号", "元件类型",
              "数量", "单位", "线束端插件型号", "元件单价", "单套插头价格", "备注", "所在图纸页"]


def bom_groups(rows: list[dict]) -> list[tuple[str, list[dict]]]:
    """BOM 行按柜内/柜外分组：[(组名, [行...]), ...]，同组连续。"""
    groups: list[tuple[str, list[dict]]] = []
    for row in rows or []:
        label = row.get("mount_name") or MOUNT_NAMES.get(row.get("mount") or "",
                                                         MOUNT_NAMES["cabinet"])
        if not groups or groups[-1][0] != label:
            groups.append((label, []))
        groups[-1][1].append(row)
    return groups


def _bom_row_values(row: dict, *, xlsx=False):
    quantity = row.get("qty", 0)
    plugs = "、".join(f"{model} × {count * quantity}"
                     for model, count in row.get("connector_counts", {}).items())
    if xlsx:
        return [row.get("seq", ""), row.get("name", ""), row.get("device_name", ""),
                row.get("model", ""),
                row.get("part_type", row.get("type_name", "")), quantity, row.get("unit", "个"),
                plugs, None, None, row.get("pages", ""), row.get("remark", "")]
    return [row.get("seq", ""), row.get("name", ""), row.get("device_name", ""),
            row.get("model", ""), row.get("type_name", ""), quantity,
            row.get("unit", "个"), plugs, None, None, row.get("remark", ""), row.get("pages", "")]


def add_table_borders(sheet):
    from openpyxl.styles import Border, Side

    rule = Side(style="thin", color="808080")
    border = Border(left=rule, right=rule, top=rule, bottom=rule)
    for row in sheet.iter_rows():
        for cell in row:
            cell.border = border


def write_bom_sheet(ws, rows, *, title="BOM"):
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    ws.title = title
    ws.append(BOM_HEADER)
    for column, width in enumerate(BOM_COLUMN_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(column)].width = width
    ws.row_dimensions[1].height = 27
    sequence = 0
    def append_part(row):
        nonlocal sequence
        sequence += 1
        ws.append(_bom_row_values(dict(row, seq=sequence), xlsx=True))

    for row in rows:
        if row.get("cabinet_body"):
            append_part(row)
    group_rows = []
    for label, group in bom_groups([row for row in rows if not row.get("cabinet_body")]):
        ws.append([label])
        group_rows.append(ws.max_row)
        for row in group:
            append_part(row)
    last_row = ws.max_row
    for row in group_rows:
        ws.merge_cells(start_row=row, start_column=2, end_row=row, end_column=len(BOM_HEADER))
    add_table_borders(ws)
    total_row = last_row + 2
    ws.cell(total_row, BOM_HEADER.index("线束端插件型号") + 1, "合计").font = Font(bold=True)
    end = max(2, last_row)
    quantity_column = get_column_letter(BOM_HEADER.index("数量") + 1)
    for heading in ("元件单价", "单套插头价格"):
        column = BOM_HEADER.index(heading) + 1
        letter = get_column_letter(column)
        cell = ws.cell(total_row, column,
                       f"=SUMPRODUCT({quantity_column}2:{quantity_column}{end},{letter}2:{letter}{end})")
        cell.font = Font(bold=True)
        cell.number_format = "#,##0.00"
    alignment = Alignment(wrap_text=True, vertical="top")
    for row in ws.iter_rows():
        for cell in row:
            cell.alignment = alignment
        lines = max(str(cell.value or "").count("\n") + 1 for cell in row)
        if lines > 1:
            ws.row_dimensions[row[0].row].height = 15 * lines
    ws.freeze_panes = "A2"


def export_bom_xlsx(rows: list[dict], path):
    from openpyxl import Workbook

    wb = Workbook()
    write_bom_sheets(wb, rows)
    wb.save(path)
    return path


def write_bom_sheets(book, rows):
    groups = {}
    for row in rows:
        key = row.get("cabinet_id"), row.get("cabinet_name")
        groups.setdefault(key, []).append(row)
    if not groups:
        write_bom_sheet(book.active, [])
        return
    initial = book.active
    used = {sheet.title.casefold() for sheet in book if sheet is not initial}
    for index, ((_, cabinet), group) in enumerate(groups.items()):
        base = re.sub(r'[\\/*?:\[\]]', "_", cabinet or "BOM").strip(" '") or "BOM"
        title = base[:31].rstrip("'")
        suffix = 1
        while title.casefold() in used:
            suffix += 1
            number = f" ({suffix})"
            title = base[:31 - len(number)] + number
        used.add(title.casefold())
        sheet = initial if index == 0 else book.create_sheet(index=index)
        write_bom_sheet(sheet, group, title=title)


def export_bom_csv(rows: list[dict], path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(CSV_BOM_HEADER)
        for label, group in bom_groups(rows):
            writer.writerow([label])    # 分组小标题行：柜内 / 柜外
            for r in group:
                writer.writerow(_bom_row_values(r))
    return path


class ComponentFindDialog(QDialog):
    """查找面板：查找类型可选「元件 / 线号」，输入关键字模糊匹配。

    「元件」结果按树展示：元件 → 插头（连接器）→ 点位；子项标注所在页与
    已放置/未放置。双击或回车定位：元件跳到首个实例，插头/点位跳到对应实例。
    placements：{part_id: [出现处, ...]}，由主窗口统一统计（跨全部页面）。
    statuses：{part_id: 'full'|'partial'|'none'}，与元件列表绿色标记同源。
    parts 需带 connectors: [{id, model, pins:[{id, number, name}]}]。
    """

    TYPE_PART = "元件"
    TYPE_WIRE = "线号"

    def __init__(self, parts, placements=None, parent=None, *, statuses=None, wire_tree):
        super().__init__(parent)
        self.setWindowTitle(i18n.tr("查找"))
        self.resize(660, 500)
        self._parts = list(parts or [])
        # 兼容旧调用：传入 id 集合时按“已放置/未放置”集合处理
        if isinstance(placements, (set, list, tuple)):
            placements = {pid: [{}] for pid in placements}
        self._placements = {k: list(v or []) for k, v in (placements or {}).items()}
        self._statuses = dict(statuses or {})
        self.wire_tree = wire_tree
        self._selected_part_id = None
        self._selected_wire = None
        self._selected_target = None

        root = QVBoxLayout(self)
        type_row = QHBoxLayout()
        type_row.addWidget(QLabel(i18n.tr("查找类型:")))
        self.cb_type = QComboBox()
        self.cb_type.addItems([i18n.tr(self.TYPE_PART), i18n.tr(self.TYPE_WIRE)])
        self.cb_type.currentIndexChanged.connect(self._on_type_changed)
        type_row.addWidget(self.cb_type, 1)
        root.addLayout(type_row)
        self.ed_search = QLineEdit()
        self.ed_search.textChanged.connect(self._refresh)
        self.ed_search.returnPressed.connect(self._accept_current)
        root.addWidget(self.ed_search)
        self.list = QTreeWidget()
        self.list.setColumnCount(2)
        self.list.setHeaderLabels([i18n.tr("结果"), i18n.tr("位置")])
        self.list.setColumnWidth(0, 430)
        self.list.setRootIsDecorated(True)
        # itemActivated 同时覆盖双击与方向键选中后回车
        self.list.itemActivated.connect(self._accept_item)
        self.list.itemClicked.connect(self._on_item_clicked)
        # 查找结果树：右键一键展开/折叠（元件 → 插头 → 点位）
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        root.addWidget(self.list, 1)
        self.wire_tree.wire_find_requested.connect(self._accept_wire)
        root.addWidget(self.wire_tree, 1)
        self.hint = QLabel()
        self.hint.setStyleSheet("color:palette(mid);")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)
        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                               | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self._accept_current)
        box.rejected.connect(self.reject)
        root.addWidget(box)
        self._on_type_changed()

    def _is_wire_mode(self):
        return self.cb_type.currentIndex() == 1

    def _list_menu(self, pos):
        """查找结果树右键：对整棵结果列表一键展开 / 一键折叠。"""
        menu = QMenu(self)
        menu.addAction(i18n.tr("一键展开"), self.list.expandAll)
        menu.addAction(i18n.tr("一键折叠"), self.list.collapseAll)
        menu.exec(self.list.viewport().mapToGlobal(pos))

    def set_type(self, search_type):
        """外部入口指定初始查找类型：'part' / 'wire'。"""
        self.cb_type.setCurrentIndex(1 if str(search_type) == "wire" else 0)

    def _on_type_changed(self, *_):
        self.wire_tree.setVisible(self._is_wire_mode())
        self.list.setVisible(not self._is_wire_mode())
        if self._is_wire_mode():
            self.ed_search.setPlaceholderText(
                i18n.tr("输入线号（支持包含匹配），双击结果跳到对应导线"))
            self.hint.setText(i18n.tr("双击候选：跳到该线号所在图纸并选中高亮导线。"))
        else:
            self.list.setHeaderLabels([i18n.tr("结果"), i18n.tr("位置")])
            self.ed_search.setPlaceholderText(
                i18n.tr("输入元件名称 / 型号（支持包含匹配）"))
            self.hint.setText(i18n.tr(
                "可展开元件查看插头与点位；双击 / 回车定位（未放置的子项会提示）。"))
        self._refresh()

    # ---------- 状态与位置文本 ----------
    def _state_text(self, state):
        if state == "full":
            return i18n.tr("已放置")
        if state == "partial":
            return i18n.tr("部分放置")
        return i18n.tr("未放置")

    @staticmethod
    def _occ_page_text(occ):
        return str(occ.get("page_name") or occ.get("page_id") or "")

    @staticmethod
    def _occ_covers(occ, cid, pid):
        """某出现处是否覆盖指定插头/点位：整件实例覆盖全部，整插头实例覆盖其点位。"""
        oc = occ.get("connector_id")
        op = occ.get("pin_id")
        if oc is None and op is None:
            return True
        if cid is not None and oc != cid:
            return False
        if pid is None:
            return op is None
        return op == pid or (oc == cid and op is None)

    def _conn_occs(self, part_id, cid):
        return [o for o in (self._placements.get(part_id) or [])
                if self._occ_covers(o, cid, None)]

    def _pin_occs(self, part_id, cid, pid):
        return [o for o in (self._placements.get(part_id) or [])
                if self._occ_covers(o, cid, pid)]

    def _set_gray(self, item, gray=True):
        brush = QBrush(QColor("#9e9e9e")) if gray else QBrush()
        for c in range(self.list.columnCount()):
            item.setForeground(c, brush)

    def _refresh(self):
        kw = self.ed_search.text().strip().lower()
        if self._is_wire_mode():
            self.wire_tree.set_filter(kw)
            return
        self.list.clear()
        for part in self._parts:
            pid = part.get("id")
            name = str(part.get("name") or "")
            dev = str(part.get("device_name") or "")
            pn = str(part.get("part_number") or "")
            text = f"{name}   {dev} {pn}".strip()
            part_hit = (not kw) or (kw in text.lower())
            state = self._statuses.get(pid)
            if state is None:
                state = "partial" if pid in self._placements else "none"
            node = QTreeWidgetItem(
                [f"{name}{(' — ' + pn) if pn else ''}",
                 self._state_text(state)])
            node.setData(0, Qt.ItemDataRole.UserRole,
                         {"kind": "part", "id": pid})
            self._set_gray(node, state == "none")
            self.list.addTopLevelItem(node)
            matched_child = False
            for c in (part.get("connectors") or []):
                cid = c.get("id")
                plug_no = str(c.get("plug_no") or "").strip()
                model = str(c.get("model") or "").strip()
                ctext = plug_no or model or str(cid)
                c_occs = self._conn_occs(pid, cid)
                c_hit = part_hit or bool(kw and any(
                    kw in value.lower() for value in (ctext, model, str(c.get("model_wire") or ""))))
                conn = QTreeWidgetItem(
                    [i18n.trf("插头: {text}", text=ctext),
                     (self._occ_page_text(c_occs[0]) if c_occs else
                      self._state_text("none"))])
                if c_occs:
                    conn.setData(0, Qt.ItemDataRole.UserRole,
                                 {"kind": "connector", "part_id": pid,
                                  "connector_id": cid,
                                  "page_id": c_occs[0].get("page_id"),
                                  "uid": c_occs[0].get("uid")})
                else:
                    conn.setData(0, Qt.ItemDataRole.UserRole,
                                 {"kind": "connector", "part_id": pid,
                                  "connector_id": cid})
                    self._set_gray(conn)
                node.addChild(conn)
                matched_child = matched_child or bool(c_hit)
                for pp in (c.get("pins") or []):
                    pnum = str(pp.get("number") or pp.get("name") or pp.get("id"))
                    ptext = i18n.trf("点位: {pin}", pin=pnum)
                    p_occs = self._pin_occs(pid, cid, pp.get("id"))
                    p_hit = c_hit or bool(kw and kw in pnum.lower() and kw)
                    pin_item = QTreeWidgetItem(
                        [ptext, (self._occ_page_text(p_occs[0]) if p_occs
                                 else self._state_text("none"))])
                    if p_occs:
                        pin_item.setData(0, Qt.ItemDataRole.UserRole,
                                         {"kind": "pin", "part_id": pid,
                                          "connector_id": cid,
                                          "pin_id": pp.get("id"),
                                          "page_id": p_occs[0].get("page_id"),
                                          "uid": p_occs[0].get("uid")})
                    else:
                        pin_item.setData(0, Qt.ItemDataRole.UserRole,
                                         {"kind": "pin", "part_id": pid,
                                          "connector_id": cid,
                                          "pin_id": pp.get("id")})
                        self._set_gray(pin_item)
                    conn.addChild(pin_item)
                    matched_child = matched_child or bool(p_hit)
            if not part_hit and not matched_child:
                self.list.takeTopLevelItem(self.list.indexOfTopLevelItem(node))
        # 有关键字时展开，便于直接看到插头/点位；无关键字时只列元件，按需手动展开
        if kw:
            self.list.expandAll()
        if self.list.topLevelItemCount() == 1:
            self.list.setCurrentItem(self.list.topLevelItem(0))

    def _on_item_clicked(self, item, column=0):
        """单击插头/点位子项即定位（未放置的仍走双击/回车提示，避免误弹窗）。"""
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        if isinstance(data, dict) and data.get("kind") in ("connector", "pin") \
                and data.get("page_id"):
            self._accept_item(item, column)

    def _accept_item(self, item, column=0):
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        if isinstance(data, dict) and data.get("kind") in ("connector", "pin"):
            if not data.get("page_id"):
                what = i18n.tr("插头") if data.get("kind") == "connector" \
                    else i18n.tr("点位")
                QMessageBox.information(
                    self, i18n.tr("查找"),
                    i18n.trf("该{what}尚未放置到图纸。", what=what))
                return   # 未放置：不跳转，面板保持打开
            self._selected_part_id = data.get("part_id")
            self._selected_target = {"page_id": data.get("page_id"),
                                     "uid": data.get("uid")}
        elif isinstance(data, dict) and data.get("kind") == "part":
            self._selected_part_id = data.get("id")
        else:
            self._selected_part_id = data   # 兼容旧数据：直接存 part_id
        self.accept()

    def _accept_wire(self, designation):
        self._selected_wire = designation
        self.accept()

    def _accept_wire_item(self, item):
        if item is not None and not item.isHidden():
            designation = item.data(0, Qt.ItemDataRole.UserRole)
            if designation:
                self._accept_wire(designation)
            elif item.childCount():
                item.setExpanded(not item.isExpanded())

    def _accept_current(self):
        if self._is_wire_mode():
            self._accept_wire_item(self.wire_tree.currentItem())
            return
        item = self.list.currentItem()
        if item is None:
            return
        self._accept_item(item)

    def selected_part_id(self):
        return self._selected_part_id

    def selected_wire(self):
        return self._selected_wire

    def selected_target(self):
        return self._selected_target
