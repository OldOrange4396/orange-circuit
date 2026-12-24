"""数据层：工程文件(.ocdb)为 SQLite 单文件。

层次：设备库(纯设备) → 柜子(顶层组织，亦为可复用零部件) → 项目零部件(柜内/柜外) → 页面元素
"""
import base64
import gzip
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from typing import NamedTuple
from uuid import uuid4

from . import category_presentation, device_identity, i18n


class _CalledDeviceSyncEntry(NamedTuple):
    device_id: int
    revision: str
    project_name: str
    new_name: str
    target: int | None
    part_number: str = ""

    is_conflict: bool = False


def single_pin_instance(element):
    shown = element.get("pins_shown")
    if isinstance(shown, str):
        try:
            shown = json.loads(shown)
        except ValueError:
            return False
    return isinstance(shown, (list, tuple)) and len(shown) == 1


def wire_pin_removal_updates(wires, removed, points, *, removed_pins=None):
    """Detach deleted pins and keep the surviving legs of each single-pin junction."""
    removed_pins = removed_pins or {}
    if not removed and not any(removed_pins.values()):
        return {}
    by_uid = {wire["uid"]: wire for wire in wires}
    geometries = {uid: wire.get("_geom") or wire.get("points") or []
                  for uid, wire in by_uid.items()}
    updates, groups = {}, {}

    def near(a, b, tolerance=0.8):
        return math.hypot(a[0] - b[0], a[1] - b[1]) <= tolerance

    def broken(wire, point):
        for mark in wire.get("break_marks") or ():
            try:
                if near((float(mark[0]), float(mark[1])), point, 1.5):
                    return True
            except (IndexError, KeyError, TypeError, ValueError):
                continue
        return False

    def connect(uid, end, host):
        data = updates.setdefault(uid, dict(by_uid[uid]))
        connection = data.get("end_conn")
        data["end_conn"] = {**(connection if isinstance(connection, dict) else {}), end: host}

    for uid, wire in by_uid.items():
        ends = {end: ref for end in ("a", "b") if (ref := wire.get(end))
                and (ref.get("el") in removed or ref.get("pin") in removed_pins.get(ref.get("el"), ()))}
        if not ends:
            continue
        base = wire.get("aux_base")
        path = geometries[uid]
        if base:
            updates[uid] = None
        else:
            data = updates[uid] = dict(wire)
            if path:
                start = int("a" not in ends and bool(wire.get("a")) and bool(wire.get("_geom")))
                stop = -1 if "b" not in ends and wire.get("b") and wire.get("_geom") else None
                data["points"] = path[start:stop]
            for end in ends:
                data[end] = None
            if removed_pins:
                detached = set(data.get("pin_detached") or ())
                detached.update(end for end, ref in ends.items()
                                if ref.get("pin") in removed_pins.get(ref.get("el"), ()))
                if detached:
                    data["pin_detached"] = sorted(detached)
            for field in ("end_conn", "end_conn_pos"):
                if isinstance(data.get(field), dict):
                    data[field] = {end: value for end, value in data[field].items() if end not in ends}
        # 普通引脚只解除引用；单点位上共享同一引脚的线端才是原有接点。
        if not wire.get("_geom"):
            continue
        for end, ref in ends.items():
            contact = path[0 if end == "a" else -1]
            if (ref["el"] in points and end not in (wire.get("pin_detached") or ())
                    and not broken(wire, contact)):
                groups.setdefault((ref["el"], ref.get("pin")), []).append((uid, end, contact))

    for group in groups.values():
        legs = {}
        for uid, end, point in group:
            if not near(point, group[0][2]):
                continue
            original = by_uid[uid]
            base = original.get("aux_base")
            if not base:
                if len(geometries[uid]) >= 2:
                    legs[uid] = (end, None)
                continue
            host_uid = base.get("uid")
            host_path = geometries.get(host_uid, [])
            if (end != "a" or len(host_path) < 2 or host_uid == uid
                    or (host_uid in updates and updates[host_uid] is None)):
                continue
            anchor = geometries[uid][-1]
            if broken(original, anchor) or broken(by_uid[host_uid], anchor):
                continue
            if near(point, anchor):
                host = updates.get(host_uid) or by_uid[host_uid]
                host_end = next((k for k, p in zip(("a", "b"), (host_path[0], host_path[-1]))
                                 if near(p, point) and not host.get(k)), None)
                legs.setdefault(host_uid, (host_end, None))
            else:
                legs[uid] = (end, host_uid)
        if len(legs) < 2:
            continue
        interior = next((uid for uid, (end, _) in legs.items() if end is None), None)
        root = interior if interior is not None else next(iter(legs))
        for uid, (end, host) in legs.items():
            if end is None:
                continue
            if host is not None:
                data = updates[uid] = dict(by_uid[uid], a=None, points=geometries[uid])
                data.pop("aux_base", None)
                data.pop("aux_connect", None)
                data["end_conn"] = {"b": host}
            peer = root if uid != root else next(other for other in legs if other != uid)
            connect(uid, end, peer)
    return updates


def terminal_sequence(connector, fallback="1"):
    """从虚拟端子或旧端子记录取自动端子序号。"""
    for key in ("model", "plug_no"):
        value = str(connector.get(key) or "")
        if re.fullmatch(r"\s*\d+(?:\s*-\s*\d+)?\s*", value):
            return value
    return str(fallback)


def terminal_pin_label(sequence, pin):
    """引脚字段为空时只显示自动序号，非空时原样追加（包括空格）。"""
    suffix = pin.get("number")
    return str(sequence) + ("" if suffix is None else str(suffix))


def has_fixed_terminal_connector(device):
    conns = device.get("connectors") or []
    name = device.get("name")
    return (device.get("category") == "terminal" and len(conns) == 1 and bool(name)
            and conns[0].get("model") == name and conns[0].get("plug_no") == name)

# 导线默认属性（直接嵌在 pages.wires JSON 里，无需 ALTER TABLE）
WIRE_DEFAULTS = {
    "color": "#212121",
    "line_width": 1.6,
    "line_type": "solid",
    "line_spacing": 100,
    "wire_designation": "",
    # 交叉跳线圆弧方向："v"=上下向线段变圆弧（默认），"h"=左右向线段变圆弧
    "arc_dir": "v",
}

# 可选线宽/线型
WIRE_LINE_WIDTHS = [0.8, 1.2, 1.6, 2.0, 2.8, 4.0]
WIRE_LINE_TYPES = [
    ("solid", "实线"),
    ("dash", "虚线"),
    ("dot", "点线"),
    ("dashdot", "点划线"),
]
WIRE_SPACING_RANGE = (50, 300)


def line_spacing(value):
    """虚线间距比例，以标准 Qt 线型的间隔为 100%。"""
    try:
        return max(WIRE_SPACING_RANGE[0], min(WIRE_SPACING_RANGE[1], int(value)))
    except (TypeError, ValueError, OverflowError):
        return WIRE_DEFAULTS["line_spacing"]


def normalize_wire(wire):
    """把旧库中的 wire dict 补齐默认字段（原地 + 返回）。"""
    for k, v in WIRE_DEFAULTS.items():
        wire.setdefault(k, v)
    return wire


SCHEMA = """
CREATE TABLE IF NOT EXISTS folders(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    parent_id INTEGER,
    kind TEXT NOT NULL DEFAULT 'page',
    cabinet_id INTEGER,
    sort_order INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pages(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id INTEGER,
    name TEXT NOT NULL,
    sort_order INTEGER DEFAULT 0,
    elements TEXT NOT NULL DEFAULT '[]',
    wires TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS devices(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    category TEXT NOT NULL DEFAULT 'other',
    subcategory TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    part_number TEXT NOT NULL DEFAULT '',
    remark TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT '',
    symbol_variant TEXT NOT NULL DEFAULT 'auto',
    connector_symbols TEXT NOT NULL DEFAULT '{}',
    layout_w REAL NOT NULL DEFAULT 0,
    layout_h REAL NOT NULL DEFAULT 0,
    layout_d REAL NOT NULL DEFAULT 0,
    layout_rot REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS project_device_snapshots(
    device_id INTEGER PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_device_origins(
    global_id INTEGER NOT NULL,
    identity TEXT NOT NULL,
    device_id INTEGER NOT NULL,
    ids TEXT NOT NULL,
    PRIMARY KEY(global_id, identity)
);
CREATE TABLE IF NOT EXISTS connectors(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    model_wire TEXT NOT NULL DEFAULT '',
    plug_no TEXT NOT NULL DEFAULT '',
    sort_order INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pins(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_id INTEGER NOT NULL,
    number TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    definition TEXT NOT NULL DEFAULT '',
    remark TEXT NOT NULL DEFAULT '',
    sort_order INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS attachments(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER NOT NULL,
    filename TEXT NOT NULL,
    data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS img_assets(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS project_parts(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'device',
    device_id INTEGER,
    cabinet_id INTEGER,
    link_cabinet_id INTEGER,
    mounting TEXT NOT NULL DEFAULT 'cabinet',
    remark TEXT NOT NULL DEFAULT '',
    sort_order INTEGER DEFAULT 0,
    quantity INTEGER,
    pin_remarks TEXT NOT NULL DEFAULT '{}',
    text_color TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cabinets(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    code TEXT NOT NULL DEFAULT '',
    remark TEXT NOT NULL DEFAULT '',
    attrs TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT '',
    folder_id INTEGER,
    doc_folder_id INTEGER,
    sort_order INTEGER DEFAULT 0,
    w REAL NOT NULL DEFAULT 0,
    h REAL NOT NULL DEFAULT 0,
    d REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS page_dividers(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id INTEGER NOT NULL,
    cabinet_id INTEGER,
    label TEXT NOT NULL DEFAULT '',
    y_pct REAL NOT NULL DEFAULT 65,
    inside_side TEXT NOT NULL DEFAULT 'top',
    color TEXT NOT NULL DEFAULT '',
    sort_order INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS nets(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT '',
    page_id INTEGER,
    sort_order INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS page_archives(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id INTEGER NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    elements TEXT NOT NULL DEFAULT '[]',
    wires TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS project_releases(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, version TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS release_blocks(
    digest BLOB PRIMARY KEY, data BLOB NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS release_files(
    release_id INTEGER NOT NULL, kind TEXT NOT NULL, position INTEGER NOT NULL,
    digest BLOB NOT NULL, PRIMARY KEY(release_id, kind, position)
) WITHOUT ROWID;
"""

CATEGORIES = [
    ("relay", "继电器"),
    ("contactor", "接触器"),
    ("controller", "控制器"),
    ("sensor", "传感器"),
    ("switch", "开关/按钮"),
    ("breaker", "断路器"),
    ("power", "电源"),
    ("terminal", "端子"),
    ("cabinet", "柜子"),
    ("other", "其他"),
]
DEFAULT_CATEGORIES = tuple(CATEGORIES)
CATEGORY_NAMES = dict(CATEGORIES)
# 元件符号变体：决定 DeviceItem 默认布局与绘制策略
SYMBOL_VARIANTS = [
    ("simple", "单体符号（传感器、开关等，一个符号多点位）"),
    ("split", "分离符号（继电器、接触器等，线圈、触点等按插头分别绘制）"),
    ("terminal", "端子排（1 个端子序号 + 多个引脚；多层用引脚名区分）"),
    ("multipage", "多页分布（控制器、电控柜等，点位可跨多张图纸排布）"),
]
SYMBOL_VARIANT_NAMES = dict(SYMBOL_VARIANTS)
# auto → 实际 variant 的类别映射
# 端子排与柜子/控制器一致：所有点位独立、顶/底层用插头区分（multipage 自动布局）；
# 旧工程仍可用显式声明的 terminal 变体（resolve_variant 接受）
_VARIANT_AUTO_MAP = {
    "relay": "split",
    "contactor": "split",
    "terminal": "multipage",
    "controller": "multipage",
    "breaker": "simple",
    "power": "simple",
    "sensor": "simple",
    "switch": "simple",
    "other": "simple",
}


def resolve_variant(category, declared):
    """把 device.symbol_variant（可能是 'auto'）解析为最终变体。"""
    v = (declared or "auto").strip()
    if not v or v == "auto":
        return _VARIANT_AUTO_MAP.get(category, "simple")
    if v in dict(SYMBOL_VARIANTS):
        return v
    return "simple"


def uses_pin_level_symbols(device):
    """逐点位放置由符号变体决定，端子排也始终按点位放置。"""
    category = device.get("category")
    return category == "terminal" or resolve_variant(
        category, device.get("symbol_variant")) in ("multipage", "terminal")


def supports_point_remarks(device):
    return device.get("category") == "cabinet" or uses_pin_level_symbols(device)


def supports_connector_remarks(device):
    return resolve_variant(device.get("category"), device.get("symbol_variant")) in ("split", "multipage")


def connector_remark_key(connector_id):
    return point_remark_key(connector_id, "")


def point_remark_key(connector_id, pin_id):
    # 同型号的多个端子共用引脚 ID，需加上各片端子的虚拟插头 ID。
    return f"{connector_id}:{pin_id}"


def decode_point_remarks(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    if not isinstance(value, dict):
        return {}
    return {key: text for key, text in value.items()
            if isinstance(key, str) and isinstance(text, str) and text.strip()}


def plug_display_name(model="", plug_no=""):
    """插头显示名：型号若以“插头”开头则去掉前缀，为空时退回插头序号。

    例：model="插头3" → "3"；model="" + plug_no="2" → "2"。
    端子排的 model（"端子N"）不受影响。
    """
    s = str(model or "").strip()
    if s.startswith("插头"):
        s = s[2:].strip()
    return s or str(plug_no or "")


# 柜内 / 柜外：只用于项目零部件相对于所属柜子的位置
MOUNT_NAMES = {"cabinet": "柜内", "field": "柜外"}

# 图框默认配置（1mm = 4px）。尺寸值即像素宽高，导出 PDF 时按 4px = 1mm 换算页面。
FRAME_SIZES = {
    "A0 横向": (4756, 3364), "A1 横向": (3364, 2376), "A2 横向": (2376, 1680),
    "A3 横向": (1680, 1188), "A4 横向": (1188, 840), "A5 横向": (840, 592),
    "A0 纵向": (3364, 4756), "A1 纵向": (2376, 3364), "A2 纵向": (1680, 2376),
    "A3 纵向": (1188, 1680), "A4 纵向": (840, 1188), "A5 纵向": (592, 840),
    "自定义": (1680, 1188),
}
FRAME_DEFAULTS = {
    "size": "A3 横向", "custom_w": 1680, "custom_h": 1188,
    "tb_w": 720, "tb_h": 160,
    "project": "项目名称", "drawing_name": "", "drawing_no": "OC-0000",
    "company": "", "designer": "", "process": "", "drafter": "",
    "standard": "", "checker": "", "approver": "", "reviewer": "",
    "date": "", "stage": "", "quantity": "", "ratio": "1:1",
    "pages_total": "1", "page_no": "1",
    # 更改记录表（与线束图共用同一套字段）
    "change_mark": "", "change_count": "", "change_zone": "",
    "change_file": "", "change_signer": "", "change_date": "",
    "cols": 8, "rows": 6,
    "divider_pct": 45, "show_divider": False,
    # 旧版字段：只用于读取旧工程时迁移，不再绘制
    "company_sub": "", "proofreader": "", "stage_mark": "",
    "scale": "1:1", "page_total": 1,
}

FRAME_CHANGE_COLUMNS = (
    ("change_mark", "标记"), ("change_count", "处数"),
    ("change_zone", "分区"), ("change_file", "更改文件号"),
    ("change_signer", "签名"), ("change_date", "日期"),
)
# 第一行沿用旧字段，已有记录直接显示在第一行。
FRAME_CHANGE_ROWS = tuple(
    tuple(key if row == 1 else f"{key}_{row}" for key, _ in FRAME_CHANGE_COLUMNS)
    for row in range(1, 4)
)

# 图框内容字段：与线束图共用同一套，按页保存。
FRAME_CONTENT_KEYS = (
    "project", "drawing_name", "drawing_no", "company",
    "designer", "process", "drafter", "standard",
    "checker", "approver", "reviewer", "date",
    "stage", "quantity", "ratio", "pages_total", "page_no",
    "title_remark",
    *(key for row in FRAME_CHANGE_ROWS for key in row),
)
FRAME_CONTENT_DEFAULTS = {key: FRAME_DEFAULTS.get(key, "")
                          for key in FRAME_CONTENT_KEYS}


def frame_size_px(cfg):
    """按图框配置返回像素尺寸 (宽, 高)；“自定义”用 custom_w / custom_h。"""
    cfg = cfg or {}
    name = cfg.get("size")
    if name == "自定义":
        try:
            w = max(200.0, float(cfg.get("custom_w") or 1680))
            h = max(200.0, float(cfg.get("custom_h") or 1188))
        except (TypeError, ValueError):
            w, h = 1680.0, 1188.0
        return w, h
    return FRAME_SIZES.get(name, (1680, 1188))


TAG_PREFIX = {
    "relay": "K", "contactor": "KM", "controller": "A", "sensor": "B",
    "switch": "S", "breaker": "Q", "power": "U", "terminal": "X", "other": "P",
    "cabinet": "C",
}
PARTS_DOC_FOLDER = "零部件说明"


def frame_page_numbers(ids):
    ids = list(ids)
    return {key: {"page_no": str(i), "pages_total": str(len(ids))}
            for i, key in enumerate(ids, 1)}


def harness_page_numbers(entries):
    return frame_page_numbers(str(h.get("id") or "") for h in entries
                              if isinstance(h, dict))

# ---------- 通用设备库（跨项目共享） ----------
# 通用库存放在程序目录的独立 SQLite 文件中，打开任何工程时自动 ATTACH（glib 别名）；
# 全局库自增 id 从 _GLOBAL_BASE 起步，与项目库 id 空间分离，按 id 大小路由读写。
_GLOBAL_BASE = 1_000_000
_GLOBAL_SEQ_TABLES = ("devices", "connectors", "pins", "attachments")
# 合并视图：项目设备 + 通用设备（JOIN 用）
_ALL_DEVICES_SQL = ("(SELECT *, 'project' AS scope FROM main.devices "
                    "UNION ALL SELECT *, 'global' AS scope FROM glib.devices)")
_ALL_CONNECTORS_SQL = ("(SELECT * FROM main.connectors "
                       "UNION ALL SELECT * FROM glib.connectors)")


_RELEASE_LIBRARY_NAME = "通用设备库-发行版.ocdb"


def _release_library_path():
    if not getattr(sys, "frozen", False) or os.environ.get("LAOJU_GLOBAL_LIB"):
        return None
    roots = (os.path.dirname(sys.executable), getattr(sys, "_MEIPASS", ""))
    candidates = [os.path.join(roots[0], _RELEASE_LIBRARY_NAME)]
    if roots[1]:
        candidates.extend(os.path.join(roots[1], name)
                          for name in (_RELEASE_LIBRARY_NAME, "通用设备库.ocdb"))
    return next((path for path in candidates if os.path.isfile(path)), None)


def global_library_path():
    """Keep the writable device library beside the executable or source tree."""
    name = "通用设备库.ocdb"
    override = os.environ.get("LAOJU_GLOBAL_LIB")
    if override:
        return override
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
        target = os.path.join(base, name)
        return target
    return os.path.join(root, name)


LIBRARY_FORMAT = "orange-circuit-device-library"
SQLITE_MAGIC = b"SQLite format 3\x00"


def library_payload_from_sqlite(raw):
    """把本地设备库 .ocdb（SQLite）解析成与 .oclib 同构的 payload。

    只读 devices / connectors / pins / attachments；设备按 id 升序，保证预览图
    下标与服务端解析顺序一致。附件与插头图片转 base64 内嵌，原文件不动。
    """
    if not raw[:16] == SQLITE_MAGIC:
        raise ValueError(i18n.tr("不是有效的设备库文件（.ocdb / .oclib）。"))
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".ocdb")
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        conn = sqlite3.connect(tmp)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            tables = {str(r["name"]) for r in rows}
            if "devices" not in tables:
                raise ValueError(i18n.tr("设备库文件里没有 devices 表。"))
            cats = {}
            if "settings" in tables:
                try:
                    row = conn.execute(
                        "SELECT value FROM settings WHERE key=?",
                        (Database.CUSTOM_CATEGORY_KEY,)).fetchone()
                    if row:
                        data = json.loads(row["value"] or "{}")
                        if isinstance(data, dict):
                            cats = data
                except (sqlite3.DatabaseError, TypeError, ValueError):
                    cats = {}
            dev_rows = [dict(r) for r in conn.execute(
                "SELECT * FROM devices ORDER BY id")]

            def rows_of(table):
                if table not in tables:
                    return []
                return [dict(r) for r in conn.execute(
                    "SELECT * FROM %s ORDER BY id" % table)]

            conn_rows = rows_of("connectors")
            pin_rows = rows_of("pins")
            att_rows = rows_of("attachments")
        finally:
            conn.close()
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass

    pins_by_conn = {}
    for p in pin_rows:
        pins_by_conn.setdefault(int(p.get("connector_id") or 0), []).append({
            "number": str(p.get("number") or ""),
            "name": str(p.get("name") or ""),
            "description": str(p.get("description") or ""),
            "definition": str(p.get("definition") or ""),
            "remark": str(p.get("remark") or ""),
            "pin_id": p.get("id"),
        })
    conns_by_dev = {}
    for c in conn_rows:
        img = c.get("image")
        conns_by_dev.setdefault(int(c.get("device_id") or 0), []).append({
            "model": str(c.get("model") or ""),
            "model_wire": str(c.get("model_wire") or ""),
            "plug_no": str(c.get("plug_no") or ""),
            "symbol": c.get("symbol") or "",
            "image_b64": base64.b64encode(img).decode() if img else "",
            "pins": pins_by_conn.get(int(c.get("id") or 0), []),
            "connector_id": c.get("id"),
        })
    atts_by_dev = {}
    for a in att_rows:
        blob = a.get("data") or b""
        atts_by_dev.setdefault(int(a.get("device_id") or 0), []).append({
            "filename": str(a.get("filename") or ""),
            "data_b64": base64.b64encode(blob).decode(),
        })
    devices = []
    for dev in dev_rows:
        did = int(dev.get("id") or 0)
        devices.append({
            "scope": "global",
            "category": str(dev.get("category") or "other"),
            "subcategory": str(dev.get("subcategory") or ""),
            "name": str(dev.get("name") or ""),
            "part_number": str(dev.get("part_number") or ""),
            "remark": str(dev.get("remark") or ""),
            "symbol_variant": str(dev.get("symbol_variant") or "auto"),
            # 与 export_library_payload 对齐：缺了这几列，.ocdb 单件下载 / 导入会丢布局尺寸与角度
            "layout_w": dev.get("layout_w") or 0,
            "layout_h": dev.get("layout_h") or 0,
            "layout_d": dev.get("layout_d") or 0,
            "layout_rot": dev.get("layout_rot") or 0,
            "symbol": dev.get("symbol") or "",
            "connectors": conns_by_dev.get(did, []),
            "attachments": atts_by_dev.get(did, []),
        })
    return {
        "format": LIBRARY_FORMAT,
        "version": 1,
        "app": "OrangeCircuit",
        "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "categories": cats,
        "devices": devices,
    }


def load_local_library_payload(path=None):
    """读取本地通用设备库文件（.ocdb）字节并解析成 payload。"""
    path = path or global_library_path()
    with open(path, "rb") as f:
        raw = f.read()
    return raw, library_payload_from_sqlite(raw)


class Database:
    """打开 path=None 时为内存库（新建未保存的工程）。"""

    @classmethod
    def open_reference(cls, path):
        """只读打开工程。旧版本补列只发生在内存副本，不执行设备库同步。"""
        from contextlib import closing
        from pathlib import Path

        db = cls.__new__(cls)
        db.path = str(path)
        db._locked_called_devices = set()
        db.conn = sqlite3.connect(":memory:", uri=True)
        db.conn.row_factory = sqlite3.Row
        try:
            uri = Path(path).resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as source:
                if not source.execute("PRAGMA table_info(pages)").fetchone():
                    raise ValueError("该文件不是有效的电气工程。")
                source.backup(db.conn)
            db.conn.executescript(SCHEMA)
            db._ensure_columns()
            library = Path(global_library_path()).resolve().as_uri() + "?mode=ro"
            db.conn.execute("ATTACH DATABASE ? AS glib", (library,))
            db.conn.execute("PRAGMA query_only=ON")
            return db
        except Exception:
            db.conn.close()
            raise

    def reference_render_copy(self):
        """柜体和线束渲染器可在私有内存库内整理缓存，不触碰参考数据。"""
        from copy import copy
        from pathlib import Path

        db = copy(self)
        db.conn = sqlite3.connect(":memory:", uri=True)
        db.conn.row_factory = sqlite3.Row
        try:
            self.conn.backup(db.conn)
            library = Path(global_library_path()).resolve().as_uri() + "?mode=ro"
            db.conn.execute("ATTACH DATABASE ? AS glib", (library,))
            return db
        except Exception:
            db.conn.close()
            raise

    def __init__(self, path=None):
        readonly = i18n.tr("文件为只读，请右键文件属性修改只读类型")
        if path and os.path.isfile(path) and not os.access(path, os.W_OK):
            raise PermissionError(readonly)
        try:
            self._open_database(path)
        except sqlite3.Error as exc:
            if getattr(self, "conn", None) is not None:
                self.conn.close()
            if (getattr(exc, "sqlite_errorcode", 0) & 255 == sqlite3.SQLITE_READONLY
                    or "readonly database" in str(exc).lower()):
                raise PermissionError(readonly) from exc
            raise

    def _open_database(self, path):
        self.path = path
        self._locked_called_devices = set()
        self.conn = sqlite3.connect(path or ":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._ensure_columns()
        self._attach_global()
        if self.library_ready("global"):
            self._restore_missing_manual_layouts()
        self.conn.create_function("called_device_locked", 1, self.called_device_is_read_only)
        self.snapshot_project_devices(only_missing=True)
        self._restore_project_devices()
        self._load_custom_categories()
        self._migrate_cabinets()
        self._ensure_default_page_dividers()
        self._migrate_project_parts()
        # 注：零部件必须归属真实柜子记录；旧工程遗留的无归属零部件在此归档
        self.migrate_orphan_parts()
        self.snapshot_project_devices(only_missing=True)
        self._restore_project_devices()
        self._repair_native_conflict_names()
        self._initialize_called_device_access()

    # ---------- 设备类型（含用户自定义） ----------
    CUSTOM_CATEGORY_KEY = "categories/custom"
    DELETED_CATEGORY_KEY = "categories/deleted"
    CATEGORY_ORDER_KEY = "categories/order"

    def _category_keys_setting(self, schema, key):
        row = self.conn.execute(f"SELECT value FROM {schema}.settings WHERE key=?",
                                (key,)).fetchone()
        try:
            data = json.loads(row["value"]) if row else []
        except (TypeError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return list(dict.fromkeys(value for value in data if isinstance(value, str)))

    def _deleted_categories(self, schema):
        return set(self._category_keys_setting(schema, self.DELETED_CATEGORY_KEY))

    def _read_custom_categories(self):
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key=?", (self.CUSTOM_CATEGORY_KEY,)).fetchone()
        if row is None:
            return {}
        try:
            data = json.loads(row["value"] or "{}")
        except (TypeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _read_global_custom_categories(self):
        """通用设备库自带的自定义类型映射（glib.settings）。"""
        try:
            row = self.conn.execute(
                "SELECT value FROM glib.settings WHERE key=?",
                (self.CUSTOM_CATEGORY_KEY,)).fetchone()
        except sqlite3.DatabaseError:
            return {}
        if row is None:
            return {}
        try:
            data = json.loads(row["value"] or "{}")
        except (TypeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_global_custom_categories(self, data):
        self.conn.execute(
            "INSERT OR REPLACE INTO glib.settings(key, value) VALUES(?,?)",
            (self.CUSTOM_CATEGORY_KEY, json.dumps(data, ensure_ascii=False)))
        self.conn.commit()

    def _persist_global_category(self, key):
        """给通用库保留项目来源的自定义类型名称，保持原类型编号。"""
        local = self._read_custom_categories()
        label = local.get(key)
        if not label or label == key:
            return
        shared = self._read_global_custom_categories()
        if shared.get(key, key) != key:
            return
        shared[key] = label
        self.conn.execute(
            "INSERT OR REPLACE INTO glib.settings(key,value) VALUES(?,?)",
            (self.CUSTOM_CATEGORY_KEY, json.dumps(shared, ensure_ascii=False)))

    def _load_custom_categories(self):
        """加载当前两套库里的类型，避免把上个工程的分类带进来。"""
        merged = dict(DEFAULT_CATEGORIES)
        merged.update(self._read_global_custom_categories())
        merged.update(self._read_custom_categories())
        deleted = self._deleted_categories("main") | self._deleted_categories("glib")
        used = {row["category"] for schema in ("main", "glib") for row in self.conn.execute(
            f"SELECT DISTINCT category FROM {schema}.devices")}
        # 旧工程仍在使用已从公共分类清单删除的类型时，保留该工程中的显示和分类。
        visible = {key: label for key, label in merged.items()
                   if key and label and (key not in deleted or key in used
                                         or category_presentation.category_deletion_protected(key))}
        visible[category_presentation.FIXED_CABINET_CATEGORY] = category_presentation.FIXED_CABINET_LABEL
        for key in sorted(used - visible.keys()):
            if key:
                visible[key] = key
        order = self._category_keys_setting("glib", self.CATEGORY_ORDER_KEY)
        order.extend(key for key in visible if key not in order)
        CATEGORIES[:] = [(key, visible[key]) for key in order if key in visible]
        CATEGORY_NAMES.clear()
        CATEGORY_NAMES.update(visible)
        for key in visible:
            TAG_PREFIX.setdefault(key, "P")

    def list_categories(self):
        """全部元件类型（内置 + 自定义），按顺序去重。"""
        self._load_custom_categories()
        seen, out = set(), []
        for key, label in CATEGORIES:
            if key in seen:
                continue
            seen.add(key)
            out.append((key, label or CATEGORY_NAMES.get(key, key)))
        return out

    def move_category(self, key, direction):
        """将可见主类型上移或下移一位，保存在本机通用设备库。"""
        visible = [type_key for type_key, _ in self.list_categories()]
        if key not in visible:
            return False
        target = visible.index(key) + direction
        if not 0 <= target < len(visible):
            return False
        order = self._category_keys_setting("glib", self.CATEGORY_ORDER_KEY)
        order.extend(type_key for type_key in visible if type_key not in order)
        source_index, target_index = order.index(key), order.index(visible[target])
        order[source_index], order[target_index] = order[target_index], order[source_index]
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO glib.settings(key,value) VALUES(?,?)",
                (self.CATEGORY_ORDER_KEY, json.dumps(order, ensure_ascii=False)))
        self._load_custom_categories()
        return True

    def add_custom_category(self, label, *, scope="project", language=None):
        """新建自定义设备类型；同名类型直接复用。返回 (key, label)。"""
        label = (label or "").strip()
        if not label:
            raise ValueError(i18n.tr("设备类型名称不能为空。"))
        self._load_custom_categories()
        for key, lbl in CATEGORIES:
            if lbl == label:
                if scope == "global":
                    with self.conn:
                        self._persist_global_category(key)
                return key, lbl
        key = f"custom_{uuid4().hex}"
        schema = "glib" if scope == "global" else "main"
        data = (self._read_global_custom_categories() if schema == "glib"
                else self._read_custom_categories())
        data[key] = label
        with self.conn:
            self.conn.execute(f"INSERT OR REPLACE INTO {schema}.settings(key, value) VALUES(?,?)",
                              (self.CUSTOM_CATEGORY_KEY, json.dumps(data, ensure_ascii=False)))
        CATEGORIES.append((key, label))
        CATEGORY_NAMES[key] = label
        TAG_PREFIX.setdefault(key, "P")
        if language:
            from .category_presentation import remember_new
            remember_new(key, label, language=language)
        return key, label

    def rename_category(self, key, label):
        if category_presentation.fixed_category(key):
            raise ValueError(i18n.tr("柜子是固定类型，不能重命名或删除。"))
        label = str(label or "").strip()
        if not label:
            raise ValueError(i18n.tr("设备类型名称不能为空。"))
        if any(other != key and name == label for other, name in self.list_categories()):
            raise ValueError(i18n.tr("已存在同名设备类型。"))
        local = self._read_custom_categories()
        shared = self._read_global_custom_categories()
        is_shared = (key in dict(DEFAULT_CATEGORIES) or key in shared
                     or self.conn.execute(
                         "SELECT 1 FROM glib.devices WHERE category=? LIMIT 1",
                         (key,)).fetchone() is not None)
        changes = {"glib": shared} if is_shared else {}
        if not is_shared or key in local:
            changes["main"] = local
        with self.conn:
            for schema, data in changes.items():
                data[key] = label
                self.conn.execute(
                    f"INSERT OR REPLACE INTO {schema}.settings(key,value) VALUES(?,?)",
                    (self.CUSTOM_CATEGORY_KEY, json.dumps(data, ensure_ascii=False)))
        self._load_custom_categories()

    def delete_category(self, key):
        """删除空主类型及其子类型清单，保留所有设备记录。"""
        if category_presentation.category_deletion_protected(key):
            message = ("柜子是固定类型，不能重命名或删除。" if category_presentation.fixed_category(key)
                       else "端子是内置类型，不能删除。")
            raise ValueError(i18n.tr(message))
        with self.conn:
            for schema in ("main", "glib"):
                if self.conn.execute(f"SELECT 1 FROM {schema}.devices WHERE category=? LIMIT 1",
                                     (key,)).fetchone():
                    raise ValueError(i18n.tr("该类型下还有零部件。请先将这些零部件改为其他类型。"))
            global_categories = self._read_global_custom_categories()
            scope = "glib" if key in dict(DEFAULT_CATEGORIES) or key in global_categories else "main"
            deleted = self._deleted_categories(scope) | {key}
            self.conn.execute(f"INSERT OR REPLACE INTO {scope}.settings(key,value) VALUES(?,?)",
                              (self.DELETED_CATEGORY_KEY, json.dumps(sorted(deleted))))
            for schema in ("main", "glib"):
                paths = self._read_subcategories(schema)
                if paths.pop(key, None) is not None:
                    self._write_subcategories(paths, schema)
        self._load_custom_categories()

    # ---------- 设备子类型 ----------
    SUBCATEGORY_KEY = "categories/sub"

    def _read_subcategories(self, schema="main"):
        """读取指定设备库保存的子类型清单。"""
        row = self.conn.execute(
            f"SELECT value FROM {schema}.settings WHERE key=?", (self.SUBCATEGORY_KEY,)).fetchone()
        if row is None:
            return {}
        try:
            data = json.loads(row["value"] or "{}")
        except (TypeError, json.JSONDecodeError):
            return {}
        if not isinstance(data, dict):
            return {}
        out = {}
        for key, labels in data.items():
            if not isinstance(labels, (list, tuple)):
                continue
            out[str(key)] = [str(x).strip() for x in labels if str(x).strip()]
        return out

    def _write_subcategories(self, data, schema="main"):
        self.conn.execute(
            f"INSERT OR REPLACE INTO {schema}.settings(key, value) VALUES(?,?)",
            (self.SUBCATEGORY_KEY, json.dumps(data, ensure_ascii=False)))

    def list_subcategories(self, parent_key):
        """父类型下的子类型名（清单 + 设备上实际使用的名称，去重保序）。"""
        parent_key = str(parent_key or "")
        labels = set()
        for p in ("main", "glib"):
            labels.update(self._read_subcategories(p).get(parent_key, ()))
            try:
                rows = self.conn.execute(
                    f"SELECT DISTINCT subcategory FROM {p}.devices "
                    "WHERE category=? AND subcategory<>''", (parent_key,))
            except sqlite3.DatabaseError:
                continue
            for r in rows:
                label = str(r["subcategory"] or "").strip()
                if label:
                    labels.add(label)
        paths = set(labels)
        for label in labels:
            parts = label.split("/")
            paths.update("/".join(parts[:index]) for index in range(1, len(parts)))
        return sorted(paths)

    def add_subcategory(self, parent_key, label, parent_subcategory="", *, scope="project",
                        language=None):
        """在选中的分类下面创建子类型，路径以 / 分隔。"""
        parent_key = str(parent_key or "")
        label = str(label or "").strip()
        if not parent_key:
            raise ValueError(i18n.tr("请先选择父类型。"))
        if not label or "/" in label:
            raise ValueError(i18n.tr("请填写子类型名称，名称中不能包含 /。"))
        path = "/".join(filter(None, (parent_subcategory, label)))
        is_new = language and path not in self.list_subcategories(parent_key)
        schema = "glib" if scope == "global" else "main"
        data = self._read_subcategories(schema)
        data[parent_key] = sorted(set(data.get(parent_key, ())) | {path})
        with self.conn:
            self._write_subcategories(data, schema)
        if is_new:
            from .category_presentation import remember_new
            remember_new(parent_key, label, path=path, language=language)
        return path

    def _move_subcategory(self, parent_key, source, target):
        labels = self.list_subcategories(parent_key)
        def moved(path):
            if path == source:
                return target
            if path.startswith(source + "/"):
                return "/".join(filter(None, (target, path[len(source) + 1:])))
            return path
        with self.conn:
            for schema in ("main", "glib"):
                for path in labels:
                    replacement = moved(path)
                    if path != replacement:
                        self.conn.execute(
                            f"UPDATE {schema}.devices SET subcategory=? "
                            "WHERE category=? AND subcategory=?", (replacement, parent_key, path))
                data = self._read_subcategories(schema)
                if parent_key in data:
                    data[parent_key] = sorted(set(filter(None, map(moved, data[parent_key]))))
                    self._write_subcategories(data, schema)

    def rename_subcategory(self, parent_key, old_label, new_label):
        new_label = str(new_label or "").strip()
        if not new_label or "/" in new_label:
            raise ValueError(i18n.tr("请填写子类型名称，名称中不能包含 /。"))
        prefix = old_label.rpartition("/")[0]
        target = "/".join(filter(None, (prefix, new_label)))
        if target != old_label and target in self.list_subcategories(parent_key):
            raise ValueError(i18n.tr("该位置已存在同名子类型。"))
        self._move_subcategory(parent_key, old_label, target)
        if target != old_label:
            from .category_presentation import move_subcategory
            move_subcategory(parent_key, old_label, target)
        return target

    def delete_subcategory(self, parent_key, label):
        """删除分类层级，其下设备和子分类上移一级。"""
        self._move_subcategory(parent_key, label, label.rpartition("/")[0])
        from .category_presentation import move_subcategory
        move_subcategory(parent_key, label, label.rpartition("/")[0], remove_root=True)

    def copy_subcategory(self, category, source, scope):
        """复制整个分类分支，以及当前设备库内该分支的设备。"""
        paths = set(self.list_subcategories(category))
        if not source or source not in paths:
            raise ValueError(i18n.tr("源设备文件夹不存在。"))
        parent, _, name = source.rpartition("/")
        new_path = "/".join(filter(None, (parent, i18n.trf("{name}-副本", name=name))))
        number = 2
        while new_path in paths:
            label = i18n.trf("{name}-副本{n}", name=name, n=number)
            new_path = "/".join(filter(None, (parent, label)))
            number += 1

        prefix = source + "/"
        branch = {path: new_path + path[len(source):]
                  for path in paths if path == source or path.startswith(prefix)}
        devices = [device for device in self.list_devices(scope=scope, summary=True)
                   if device["category"] == category and device["subcategory"] in branch]
        copies = []
        try:
            for device in devices:
                name = self.unique_copy_name(device["name"], scope)
                copies.append(self.copy_device_to_library(
                    device["id"], scope, name, subcategory=branch[device["subcategory"]]))
            schema = "glib" if scope == "global" else "main"
            data = self._read_subcategories(schema)
            data[category] = sorted(set(data.get(category, ())) | set(branch.values()))
            with self.conn:
                self._write_subcategories(data, schema)
        except Exception:
            self.conn.rollback()
            for device_id in copies:
                self.delete_device(device_id)
            raise
        return new_path

    def copy_category(self, category, scope):
        """复制主类型、全部子类型和当前库中的设备。"""
        categories = dict(self.list_categories())
        if category not in categories:
            raise ValueError(i18n.tr("源设备类型不存在。"))
        name = categories[category]
        label = i18n.trf("{name}-副本", name=name)
        number = 2
        while label in categories.values():
            label = i18n.trf("{name}-副本{n}", name=name, n=number)
            number += 1

        new_category = f"custom_{uuid4().hex}"
        paths = self.list_subcategories(category)
        schema = "glib" if scope == "global" else "main"
        devices = self.list_devices(scope=scope, summary=True)
        copies = []
        try:
            for device in devices:
                if device["category"] == category:
                    new_name = self.unique_copy_name(device["name"], scope)
                    copies.append(self.copy_device_to_library(
                        device["id"], scope, new_name, category=new_category))
            types = (self._read_global_custom_categories() if scope == "global"
                     else self._read_custom_categories())
            types[new_category] = label
            data = self._read_subcategories(schema)
            data[new_category] = paths
            with self.conn:
                self.conn.execute(
                    f"INSERT OR REPLACE INTO {schema}.settings(key,value) VALUES(?,?)",
                    (self.CUSTOM_CATEGORY_KEY, json.dumps(types, ensure_ascii=False)))
                self._write_subcategories(data, schema)
        except Exception:
            for device_id in copies:
                self.delete_device(device_id)
            raise
        self._load_custom_categories()
        from .category_presentation import remember_new
        remember_new(new_category, label)
        return new_category

    # ---------- 通用设备库（跨项目共享，ATTACH 为 glib） ----------
    def _attach_global(self):
        """ATTACH 程序目录下的通用设备库；首次创建时自动灌入示例设备。"""
        gpath = global_library_path()
        first = not os.path.exists(gpath)
        self.conn.execute("ATTACH DATABASE ? AS glib", (gpath,))
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS glib.devices(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL DEFAULT 'other',
            subcategory TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL,
            part_number TEXT NOT NULL DEFAULT '',
            remark TEXT NOT NULL DEFAULT '',
            symbol TEXT NOT NULL DEFAULT '',
            symbol_variant TEXT NOT NULL DEFAULT 'auto',
            connector_symbols TEXT NOT NULL DEFAULT '{}',
            layout_w REAL NOT NULL DEFAULT 0,
            layout_h REAL NOT NULL DEFAULT 0,
            layout_d REAL NOT NULL DEFAULT 0,
            layout_rot REAL NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS glib.connectors(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL,
            model TEXT NOT NULL DEFAULT '',
            model_wire TEXT NOT NULL DEFAULT '',
            plug_no TEXT NOT NULL DEFAULT '',
            sort_order INTEGER DEFAULT 0,
            symbol TEXT NOT NULL DEFAULT '',
            image BLOB
        );
        CREATE TABLE IF NOT EXISTS glib.pins(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            connector_id INTEGER NOT NULL,
            number TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            definition TEXT NOT NULL DEFAULT '',
            remark TEXT NOT NULL DEFAULT '',
            sort_order INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS glib.attachments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            data BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS glib.project_device_sync(
            project_key TEXT NOT NULL,
            device_id INTEGER NOT NULL,
            global_id INTEGER NOT NULL,
            revision TEXT NOT NULL,
            project_name TEXT,
            PRIMARY KEY(project_key, device_id)
        );
        CREATE TABLE IF NOT EXISTS glib.device_sync_conflicts(
            device_id INTEGER PRIMARY KEY,
            original_name TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS glib.release_sources(
            name TEXT NOT NULL, part_number TEXT NOT NULL, digest TEXT NOT NULL,
            device_id INTEGER, PRIMARY KEY(name, part_number)
        );
        CREATE TABLE IF NOT EXISTS glib.deleted_definitions(
            digest TEXT PRIMARY KEY, name TEXT NOT NULL, part_number TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS glib.settings(
            key TEXT PRIMARY KEY,
            value TEXT
        );
        """)
        if "project_name" not in {r["name"] for r in self.conn.execute(
                "PRAGMA glib.table_info(project_device_sync)")}:
            self.conn.execute("ALTER TABLE glib.project_device_sync ADD COLUMN project_name TEXT")
        # 旧通用库迁移：connectors 增加线束端型号列、插头序号列
        gcols = [r["name"] for r in self.conn.execute("PRAGMA glib.table_info(connectors)")]
        if "model_wire" not in gcols:
            self.conn.execute(
                "ALTER TABLE glib.connectors ADD COLUMN model_wire TEXT NOT NULL DEFAULT ''")
        if "plug_no" not in gcols:
            self.conn.execute(
                "ALTER TABLE glib.connectors ADD COLUMN plug_no TEXT NOT NULL DEFAULT ''")
        # 旧通用库迁移：pins 增加引脚定义列
        gpin_cols = [r["name"] for r in self.conn.execute("PRAGMA glib.table_info(pins)")]
        if "definition" not in gpin_cols:
            self.conn.execute(
                "ALTER TABLE glib.pins ADD COLUMN definition TEXT NOT NULL DEFAULT ''")
        if "remark" not in gpin_cols:
            self.conn.execute(
                "ALTER TABLE glib.pins ADD COLUMN remark TEXT NOT NULL DEFAULT ''")
        # 旧通用库迁移：设备增加布局图宽高（柜内布局按 mm 等比渲染）
        gdev_cols = [r["name"] for r in self.conn.execute("PRAGMA glib.table_info(devices)")]
        if "layout_w" not in gdev_cols:
            self.conn.execute(
                "ALTER TABLE glib.devices ADD COLUMN layout_w REAL NOT NULL DEFAULT 0")
        if "layout_h" not in gdev_cols:
            self.conn.execute(
                "ALTER TABLE glib.devices ADD COLUMN layout_h REAL NOT NULL DEFAULT 0")
        if "layout_d" not in gdev_cols:
            self.conn.execute(
                "ALTER TABLE glib.devices ADD COLUMN layout_d REAL NOT NULL DEFAULT 0")
        if "layout_rot" not in gdev_cols:
            self.conn.execute(
                "ALTER TABLE glib.devices ADD COLUMN layout_rot REAL NOT NULL DEFAULT 0")
        # 旧通用库迁移：设备增加子类型（父类型下的第二级分类）
        if "subcategory" not in gdev_cols:
            self.conn.execute(
                "ALTER TABLE glib.devices ADD COLUMN subcategory TEXT NOT NULL DEFAULT ''")
        # 全局库自增 id 从 _GLOBAL_BASE 起步，避免与项目库 id 冲突
        for tbl in _GLOBAL_SEQ_TABLES:
            self.conn.execute(
                "INSERT OR IGNORE INTO glib.sqlite_sequence(name, seq) VALUES(?, ?)",
                (tbl, _GLOBAL_BASE - 1))
        self.conn.commit()
        release_library = _release_library_path()
        if release_library and os.path.abspath(release_library) != os.path.abspath(gpath):
            self._merge_release_library(release_library)
        elif first and not release_library:
            try:
                self.seed_sample_devices(scope="global")
            except Exception:
                pass

    @staticmethod
    def _is_global(item_id):
        """按 id 判断归属库：>= _GLOBAL_BASE 为通用库，否则为项目库。"""
        return item_id is not None and int(item_id) >= _GLOBAL_BASE

    # ---------- 兼容旧工程文件 ----------
    def _columns(self, table):
        return [r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")]

    def _ensure_columns(self):
        specs = {
            "devices": [("subcategory", "TEXT NOT NULL DEFAULT ''"),
                        ("symbol", "TEXT NOT NULL DEFAULT ''"),
                        ("symbol_variant", "TEXT NOT NULL DEFAULT 'auto'"),
                        ("connector_symbols", "TEXT NOT NULL DEFAULT '{}'"),
                        ("layout_w", "REAL NOT NULL DEFAULT 0"),
                        ("layout_h", "REAL NOT NULL DEFAULT 0"),
                        ("layout_d", "REAL NOT NULL DEFAULT 0"),
                        ("layout_rot", "REAL NOT NULL DEFAULT 0")],
            "pages": [("wires", "TEXT NOT NULL DEFAULT '[]'"),
                      ("last_archive_version", "TEXT NOT NULL DEFAULT ''"),
                      ("frame", "TEXT NOT NULL DEFAULT '{}'")],
            "page_archives": [("version", "TEXT NOT NULL DEFAULT ''")],
            "folders": [("parent_id", "INTEGER"), ("kind", "TEXT NOT NULL DEFAULT 'page'"),
                        ("cabinet_id", "INTEGER"), ("mounting", "TEXT")],
            "cabinets": [("code", "TEXT NOT NULL DEFAULT ''"),
                         ("attrs", "TEXT NOT NULL DEFAULT ''"),
                         ("symbol", "TEXT NOT NULL DEFAULT ''"),
                         ("folder_id", "INTEGER"), ("doc_folder_id", "INTEGER"),
                         ("w", "REAL NOT NULL DEFAULT 0"),
                         ("h", "REAL NOT NULL DEFAULT 0"),
                         ("d", "REAL NOT NULL DEFAULT 0")],
            "project_parts": [("link_cabinet_id", "INTEGER"),
                              ("connector_id", "INTEGER"),
                              ("part_folder_id", "INTEGER"),
                              ("quantity", "INTEGER"),
                              ("pin_remarks", "TEXT NOT NULL DEFAULT '{}'"),
                              ("text_color", "TEXT NOT NULL DEFAULT ''")],
            "connectors": [("symbol", "TEXT NOT NULL DEFAULT ''"),
                           ("image", "BLOB"),
                           ("model_wire", "TEXT NOT NULL DEFAULT ''"),
                           ("plug_no", "TEXT NOT NULL DEFAULT ''")],
            "page_dividers": [("inside_side", "TEXT NOT NULL DEFAULT 'bottom'"),
                              ("color", "TEXT NOT NULL DEFAULT ''")],
            "pins": [("definition", "TEXT NOT NULL DEFAULT ''"),
                     ("remark", "TEXT NOT NULL DEFAULT ''")],
            "cabinet_dims": [("style", "TEXT NOT NULL DEFAULT ''"),
                             ("pt_a", "TEXT NOT NULL DEFAULT ''"),
                             ("pt_b", "TEXT NOT NULL DEFAULT ''")],
        }
        for table, cols in specs.items():
            have = self._columns(table)
            if not have:
                continue   # 表尚未创建（如 cabinet_dims 由 CabinetStore 建），跳过
            for name, decl in cols:
                if name not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        self.conn.commit()

    def _migrate_cabinets(self):
        """保证柜子存在、每个柜子有图纸文件夹/零部件说明文件夹/柜本体零部件。

        全新工程（无零部件无页面）不再自动创建柜子，由用户手动添加；
        旧工程兼容：无柜子但有零部件/页面时自动归档到默认柜子。
        """
        if not self.list_cabinets():
            has_parts = self.conn.execute("SELECT COUNT(*) c FROM project_parts").fetchone()["c"]
            has_pages = self.conn.execute("SELECT COUNT(*) c FROM pages").fetchone()["c"]
            if not (has_parts or has_pages):
                return   # 全新工程：等待用户手动新建柜子
            self.create_cabinet("A 柜")   # 旧工程归档
        first = self.list_cabinets()[0]["id"]
        self.conn.execute("UPDATE project_parts SET cabinet_id=? WHERE cabinet_id IS NULL", (first,))
        self.conn.commit()
        for cab in self.list_cabinets():
            self._ensure_cabinet_assets(cab["id"])
            self._ensure_cabinet_device(cab["id"])

    # ---------- 图框设置 ----------
    def get_frame_settings(self):
        cfg = dict(FRAME_DEFAULTS)
        rows = self.conn.execute("SELECT key, value FROM settings WHERE key='frame'").fetchall()
        raw = {}
        if rows:
            try:
                raw = json.loads(rows[0]["value"])
                if isinstance(raw, dict):
                    cfg.update(raw)
            except (json.JSONDecodeError, TypeError):
                raw = {}
        if "reviewer" not in raw:
            # 旧工程键迁移：与线束图统一为 checker=校对、reviewer=审核
            cfg["reviewer"] = str(raw.get("checker") or "")
            cfg["checker"] = str(raw.get("proofreader") or "")
            cfg["stage"] = str(raw.get("stage_mark") or "")
            cfg["ratio"] = str(raw.get("scale") or cfg.get("ratio") or "1:1")
            cfg["pages_total"] = str(raw.get("page_total")
                                     or cfg.get("pages_total") or "1")
        return cfg

    def save_frame_settings(self, cfg):
        merged = dict(FRAME_DEFAULTS)
        merged.update(cfg)
        self.conn.execute("INSERT INTO settings(key, value) VALUES('frame', ?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (json.dumps(merged, ensure_ascii=False),))
        self.conn.commit()

    # ---------- 图框内容（按图纸页独立） ----------
    def schematic_page_numbers(self):
        """与图纸树一致，先列当前目录的图纸，再依次进入子目录。"""
        children, pages, groups = {}, {}, {}
        for folder in self.list_folders():
            if folder["kind"] in ("part", "parts_doc") or folder["name"] == PARTS_DOC_FOLDER:
                continue
            children.setdefault(folder["parent_id"], []).append(folder)
        for row in self.conn.execute("SELECT id, folder_id FROM pages ORDER BY sort_order, id"):
            pages.setdefault(row["folder_id"], []).append(row["id"])

        def visit(parent, cabinet):
            for folder in children.get(parent, ()):
                fid = folder["id"]
                group = folder.get("cabinet_id") or cabinet
                if folder["kind"] == "cabinet" and not folder.get("cabinet_id"):
                    group = ("folder", fid)
                groups.setdefault(group, []).extend(pages.get(fid, ()))
                visit(fid, group)

        visit(None, None)
        groups.setdefault(None, []).extend(pages.get(None, ()))
        numbers = {}
        for ids in groups.values():
            numbers.update(frame_page_numbers(ids))
        return numbers

    def get_page_frame(self, page_id, *, numbers=None):
        content = self._stored_page_frame(page_id)
        if numbers is None:
            numbers = self.schematic_page_numbers()
        content.update(numbers.get(page_id, {}))
        return content

    def _stored_page_frame(self, page_id):
        """读取某页的图框内容；旧工程没有页面数据时回退到工程级旧内容。"""
        content = dict(FRAME_CONTENT_DEFAULTS)
        raw = {}
        if page_id is not None:
            row = self.conn.execute("SELECT frame FROM pages WHERE id=?",
                                    (page_id,)).fetchone()
            if row is not None:
                try:
                    raw = json.loads(row["frame"] or "{}")
                except (json.JSONDecodeError, TypeError):
                    raw = {}
        if isinstance(raw, dict) and raw:
            for key in FRAME_CONTENT_KEYS:
                if key in raw:
                    content[key] = str(raw.get(key) or "")
            return content
        # 升级前的单份内容：作为所有旧页面的默认值
        legacy = self.get_frame_settings()
        for key in FRAME_CONTENT_KEYS:
            content[key] = str(legacy.get(key, content[key]) or "")
        return content

    def save_page_frame(self, page_id, content):
        """把图框内容写回单张图纸页（不影响其它页）。"""
        data = {key: str((content or {}).get(key) or "")
                for key in FRAME_CONTENT_KEYS}
        self.conn.execute("UPDATE pages SET frame=? WHERE id=?",
                          (json.dumps(data, ensure_ascii=False), page_id))
        self.conn.commit()

    def frame_cfg_for_page(self, page_id):
        """尺寸（工程级）+ 内容（该页）合并成绘制用配置。"""
        cfg = dict(self.get_frame_settings())
        cfg.update(self.get_page_frame(page_id))
        return cfg

    # ---------- 工程 ----------
    def save_as(self, path):
        self.snapshot_project_devices()
        try:
            from .cabinet_text_style import persist_project_text_styles
            persist_project_text_styles(self)
        except Exception:
            pass
        target = sqlite3.connect(path)
        self.conn.backup(target)
        target.commit()
        target.close()
        self.conn.close()
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.path = path
        self._attach_global()   # 重连后重新挂载通用设备库
        self._initialize_called_device_access()

    def _project_device_ids(self):
        queries = ["SELECT device_id FROM project_parts"]
        if self._columns("cabinet_layout_items"):
            queries.append("SELECT device_id FROM cabinet_layout_items")
        return {row[0] for row in self.conn.execute(" UNION ".join(queries))
                if self._is_global(row[0])}

    def used_project_device_ids(self):
        """Return device IDs used by this project, including linked General Library entries."""
        queries = [
            "SELECT device_id FROM main.project_parts",
            f"SELECT c.device_id FROM main.project_parts p JOIN {_ALL_CONNECTORS_SQL} c "
            "ON c.id=p.connector_id",
        ]
        layout = self._columns("cabinet_layout_items")
        if layout:
            queries.append("SELECT device_id FROM main.cabinet_layout_items")
        for table, columns in (("cabinet_holes", self._columns("cabinet_holes")),
                               ("cabinet_layout_items", layout)):
            if "part_id" in columns:
                queries.append(
                    f"SELECT c.device_id FROM main.{table} t JOIN {_ALL_CONNECTORS_SQL} c "
                    "ON c.id=-t.part_id WHERE t.part_id<0")
        used = " UNION ".join(queries)
        key = self.get_setting(self.CALLED_PROJECT_KEY)
        return {row[0] for row in self.conn.execute(
            f"WITH used(device_id) AS ({used}) SELECT device_id FROM used WHERE device_id>0 "
            "UNION SELECT s.global_id FROM used "
            "JOIN glib.project_device_sync s ON s.device_id=used.device_id AND s.project_key=? "
            "JOIN (SELECT DISTINCT device_id FROM main.project_device_origins) o ON o.device_id=s.device_id "
            "JOIN glib.devices d ON d.id=s.global_id", (key,))}

    def _device_library_rows(self, device_id, schema):
        device = self.conn.execute(f"SELECT * FROM {schema}.devices WHERE id=?",
                                   (device_id,)).fetchone()
        if device is None:
            return None
        args = (device_id,)
        connectors = self.conn.execute(
            f"SELECT * FROM {schema}.connectors WHERE device_id=? ORDER BY id",
            args)
        pins = self.conn.execute(
            f"SELECT * FROM {schema}.pins WHERE connector_id IN "
            f"(SELECT id FROM {schema}.connectors WHERE device_id=?) ORDER BY id", args)
        attachments = self.conn.execute(
            f"SELECT * FROM {schema}.attachments WHERE device_id=? ORDER BY id", args)
        return {"devices": [dict(device)], "connectors": list(map(dict, connectors)),
                "pins": list(map(dict, pins)), "attachments": list(map(dict, attachments))}

    def _snapshot_project_device(self, device_id):
        if not self._is_global(device_id):
            return
        rows = self._device_library_rows(device_id, "glib")
        if rows is None:
            return
        category = rows["devices"][0]["category"]
        category_label = self._read_global_custom_categories().get(category)
        for records in rows.values():
            for record in records:
                for field, value in record.items():
                    if isinstance(value, bytes):
                        record[field] = {"base64": base64.b64encode(value).decode("ascii")}
        if category_label:
            rows["category_label"] = category_label
        self.conn.execute(
            "INSERT INTO project_device_snapshots(device_id, data) VALUES(?,?) "
            "ON CONFLICT(device_id) DO UPDATE SET data=excluded.data "
            "WHERE project_device_snapshots.data<>excluded.data",
            (device_id, json.dumps(rows, ensure_ascii=False)))

    def snapshot_project_devices(self, only_missing=False):
        """保存工程实际引用的通用设备定义，供其他电脑打开工程时恢复。"""
        ids = self._project_device_ids()
        if only_missing:
            ids.difference_update(row[0] for row in self.conn.execute(
                "SELECT device_id FROM project_device_snapshots"))
        with self.conn:
            if not only_missing:
                self._refresh_called_device_names()
            for device_id in sorted(ids):
                self._snapshot_project_device(device_id)

    def _snapshot_project_device_if_needed(self, device_id):
        if self._is_global(device_id) and not self.conn.execute(
                "SELECT 1 FROM project_device_snapshots WHERE device_id=?",
                (device_id,)).fetchone():
            self._snapshot_project_device(device_id)

    def _insert_snapshot_rows(self, table, rows, parent_ids=None, *, schema="main", connectors=None):
        new_ids = {}
        columns = {r["name"] for r in self.conn.execute(f"PRAGMA {schema}.table_info({table})")}
        for saved in rows:
            row = {key: (base64.b64decode(value["base64"])
                         if isinstance(value, dict) else value)
                   for key, value in saved.items() if key != "id" and key in columns}
            if parent_ids:
                field, mapping = parent_ids
                row[field] = mapping[row[field]]
            if table == "attachments" and connectors is not None:
                row["filename"] = self._remap_gallery_filename(row["filename"], connectors)
            cur = self.conn.execute(
                f"INSERT INTO {schema}.{table}({', '.join(row)}) "
                f"VALUES({', '.join('?' for _ in row)})", tuple(row.values()))
            new_ids[saved["id"]] = cur.lastrowid
        return new_ids

    @staticmethod
    def _remap_snapshot_refs(value, ids):
        """更新工程 JSON 中存储的设备、插头、引脚和附件引用。"""
        reference_tables = {"device_id": "devices", "connector_id": "connectors",
                            "pin_id": "pins", "attachment_id": "attachments"}

        def remap_id(old, table):
            if type(old) not in (int, str):
                return old
            try:
                number = int(old)
            except ValueError:
                return old
            mapping = ids[table]
            if number in mapping:
                new = mapping[number]
            elif table == "connectors" and number < 0:
                base, index = divmod(-number, 1000)
                new = -(mapping[base] * 1000 + index) if base in mapping else number
            else:
                new = number
            return old if new == number else str(new) if isinstance(old, str) else new

        def visit(obj):
            if isinstance(obj, list):
                return [visit(item) for item in obj]
            if not isinstance(obj, dict):
                return obj
            result = {}
            for key, item in obj.items():
                if key in reference_tables:
                    item = remap_id(item, reference_tables[key])
                elif key == "text" and isinstance(item, str):
                    item = re.sub(r"\{(pin|pin_def|pin_desc|pin_remark|point_remark):(\d+)\}",
                                  lambda match: "{" + match[1] + ":" + remap_id(match[2], "pins") + "}",
                                  item)
                elif key == "pin" and "el" in obj:
                    item = remap_id(item, "pins")
                elif key == "pins_shown":
                    encoded = isinstance(item, str)
                    try:
                        shown = json.loads(item or "null") if encoded else item
                    except ValueError:
                        shown = None
                    if isinstance(shown, list):
                        mapped = [remap_id(pin, "pins") for pin in shown]
                        if mapped != shown:
                            item = json.dumps(mapped) if encoded else mapped
                elif key in ("pin_symbols", "pin_template_plugs", "connector_symbols") \
                        and isinstance(item, dict):
                    table = "pins" if key == "pin_symbols" else "connectors"
                    item = {remap_id(k, table): visit(v) for k, v in item.items()}
                elif key in ("pin_remarks", "schematic_remarks") and isinstance(item, dict):
                    updated = {}
                    for k, remark in item.items():
                        connector, sep, pin = k.partition(":")
                        if sep:
                            k = point_remark_key(remap_id(connector, "connectors"),
                                                 remap_id(pin, "pins"))
                        updated[k] = remark
                    item = updated
                else:
                    item = visit(item)
                result[key] = item
            return result

        return visit(value)

    @staticmethod
    def inherited_pin_symbol(symbols, source_pin_id, pin_id, label):
        """复制多页符号首个点位的图形，并把引脚引用改为目标点位。"""
        source = symbols.get(str(source_pin_id), symbols.get(source_pin_id))
        if not isinstance(source, dict) or not isinstance(source.get("shapes"), list):
            return None
        refs = {"devices": {}, "connectors": {}, "pins": {source_pin_id: pin_id},
                "attachments": {}}
        symbol = Database._remap_snapshot_refs(source, refs)
        for point in symbol.get("pins") or []:
            point.update(pin_id=pin_id, label=label)
        return symbol

    def _embed_device_rows(self, rows, *, library_key=None, refresh_definition=False):
        device = rows["devices"][0]
        global_id = device["id"]
        identity = self._called_origin_identity(device, library_key)
        if not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")
        previous = self.conn.execute(
            "SELECT o.ids, o.device_id, d.name FROM project_device_origins o "
            "JOIN devices d ON d.id=o.device_id "
            "WHERE o.global_id=? AND o.identity=?", (global_id, identity)).fetchone()
        if previous and not refresh_definition and (not library_key or (previous["name"] == device["name"]
                and self.called_device_library_target(previous["device_id"]) in (None, global_id))):
            return {table: {int(old): new for old, new in values.items()}
                    for table, values in json.loads(previous["ids"]).items()}
        ids = self._find_existing_project_device(rows)
        if ids is None:
            ids = self._copy_definition_to_project(rows)
        if refresh_definition and previous and previous["device_id"] != ids["devices"][global_id]:
            old_identity = json.dumps([*json.loads(identity), previous["device_id"]])
            self.conn.execute(
                "INSERT OR IGNORE INTO project_device_origins(global_id, identity, device_id, ids) "
                "VALUES(?,?,?,?)", (global_id, old_identity, previous["device_id"], previous["ids"]))
        self.conn.execute(
            "INSERT OR REPLACE INTO project_device_origins(global_id, identity, device_id, ids) "
            "VALUES(?,?,?,?)", (global_id, identity, ids["devices"][global_id], json.dumps(ids)))
        if rows.get("category_label"):
            categories = self._read_custom_categories()
            if device["category"] not in categories:
                categories[device["category"]] = rows["category_label"]
                self.conn.execute(
                    "INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)",
                    (self.CUSTOM_CATEGORY_KEY, json.dumps(categories, ensure_ascii=False)))
        return ids

    def _copy_definition_to_project(self, rows):
        devices = self._insert_snapshot_rows("devices", rows["devices"])
        connectors = self._insert_snapshot_rows(
            "connectors", rows["connectors"], ("device_id", devices))
        pins = self._insert_snapshot_rows("pins", rows["pins"], ("connector_id", connectors))
        attachments = self._insert_snapshot_rows(
            "attachments", rows["attachments"], ("device_id", devices), connectors=connectors)
        ids = dict(devices=devices, connectors=connectors, pins=pins, attachments=attachments)
        self._restore_device_json_refs(ids, definitions_only=True)
        return ids

    def _find_existing_project_device(self, rows, schema="main", *, native=False):
        """Compare complete device definitions after normalizing library-specific IDs."""
        source = rows["devices"][0]
        candidates = self.conn.execute(
            f"SELECT id FROM {schema}.devices WHERE name=? AND category=? "
            "AND part_number=? ORDER BY id", (source["name"], source["category"], source["part_number"]))
        eligible = self.called_device_ids() if schema == "main" else None
        for candidate in candidates:
            if eligible is not None and (candidate["id"] in eligible) == native:
                continue
            current = self._device_library_rows(candidate["id"], schema)
            if any(len(rows[table]) != len(current[table]) for table in _GLOBAL_SEQ_TABLES):
                continue
            ids = {table: {old["id"]: new["id"] for old, new in zip(rows[table], current[table])}
                   for table in _GLOBAL_SEQ_TABLES}
            def matches(old, new):
                for field, value in old.items():
                    if field == "id" or field not in new:
                        continue
                    if isinstance(value, dict):
                        value = base64.b64decode(value["base64"])
                    actual = new[field]
                    if field in ("symbol", "connector_symbols") and value != actual:
                        try:
                            decoded = {field: json.loads(value or "null")}
                            value = self._remap_snapshot_refs(decoded, ids)[field]
                            actual = json.loads(actual or "null")
                        except (TypeError, ValueError):
                            return False
                    elif field == "filename":
                        value = self._remap_gallery_filename(value, ids["connectors"])
                    elif field == "device_id":
                        value = ids["devices"].get(value, value)
                    elif field == "connector_id":
                        value = ids["connectors"].get(value, value)
                    if value != actual:
                        return False
                return True

            if all(matches(old, new) for table in _GLOBAL_SEQ_TABLES
                   for old, new in zip(rows[table], current[table])):
                return ids
        return None

    def project_device_reference(self, *, refresh_definition=False, **fields):
        """Resolve a selected library device to its persistent project copy."""
        device_id = fields.get("device_id")
        if not self._is_global(device_id):
            return fields
        rows = self._device_library_rows(device_id, "glib")
        if rows is None:
            raise ValueError(i18n.tr("源设备不存在，可能已被删除。"))
        rows["category_label"] = self._read_global_custom_categories().get(rows["devices"][0]["category"])
        if not self.conn.in_transaction:
            self.conn.execute("BEGIN IMMEDIATE")
        self._refresh_called_device_names(device_id)
        ids = self._embed_device_rows(rows, library_key=self._called_library_key(),
                                      refresh_definition=refresh_definition)
        local_id = ids["devices"][device_id]
        if self.library_ready("global") and refresh_definition:
            self._accept_called_device(local_id, device_id)
        elif self.library_ready("global") and not self._called_device_receipt(local_id):
            local = self._device_library_rows(local_id, "main")
            match = self._find_existing_project_device(local, "glib")
            if match:
                self._accept_called_device(local_id, match["devices"][local_id], local)
                self._locked_called_devices.discard(local_id)
        return self._remap_snapshot_refs(fields, ids)

    GALLERY_LAYOUT_PREFIX = "__device_gallery_layout__"
    GALLERY_CONNECTOR_PREFIX = "__device_gallery_connector__"
    CALLED_PROJECT_KEY = "library/called_project_key"

    @classmethod
    def _remap_gallery_filename(cls, name, connectors):
        if name.startswith(cls.GALLERY_CONNECTOR_PREFIX):
            connector, sep, filename = name[len(cls.GALLERY_CONNECTOR_PREFIX):].partition("__")
            if sep and connector.isdecimal() and int(connector) in connectors:
                return f"{cls.GALLERY_CONNECTOR_PREFIX}{connectors[int(connector)]}__{filename}"
        return name

    def _called_library_key(self):
        key = "library/installation_key"
        row = self.conn.execute("SELECT value FROM glib.settings WHERE key=?", (key,)).fetchone()
        if row:
            return row["value"]
        if not self.library_ready("global"):
            return "readonly:" + hashlib.sha256(os.fsencode(global_library_path())).hexdigest()
        value = uuid4().hex
        self.conn.execute("INSERT INTO glib.settings(key,value) VALUES(?,?)", (key, value))
        return value

    @staticmethod
    def _called_origin_identity(device, library_key):
        fields = [device.get(key) for key in ("category", "name", "part_number")]
        return json.dumps([library_key, *fields] if library_key else fields)

    def _repair_native_conflict_names(self):
        """Undo erroneous native renames only with an unchanged sync receipt."""
        key = self.get_setting(self.CALLED_PROJECT_KEY)
        if not key or not self.library_ready("global"):
            return
        with self.conn:
            records = self.conn.execute(
                "SELECT d.id,d.name,s.revision,c.original_name FROM main.devices d "
                "JOIN glib.project_device_sync s ON s.device_id=d.id AND s.project_key=? "
                "JOIN glib.device_sync_conflicts c ON c.device_id=s.global_id "
                "WHERE d.name=s.project_name AND NOT EXISTS "
                "(SELECT 1 FROM main.project_device_origins o WHERE o.device_id=d.id)", (key,))
            for did, name, revision, original in records.fetchall():
                if original == name or device_identity.base_name(name) != original:
                    continue
                if self._called_revision(self._device_library_rows(did, "main")) != revision:
                    continue
                self._rename_fixed_terminal_connector("main", did, original)
                self.conn.execute("UPDATE main.devices SET name=? WHERE id=?", (original, did))
                self.conn.execute("DELETE FROM glib.project_device_sync WHERE project_key=? AND device_id=?",
                                  (key, did))

    def called_device_ids(self):
        return {r[0] for r in self.conn.execute(
            "SELECT DISTINCT device_id FROM project_device_origins JOIN devices "
            "ON devices.id=project_device_origins.device_id")}

    def _called_device_revision_pairs(self):
        return self.conn.execute(
            "SELECT DISTINCT old.id, current.id FROM main.project_device_origins a "
            "JOIN main.project_device_origins b ON b.global_id=a.global_id AND b.device_id<>a.device_id "
            "JOIN main.devices old ON old.id=a.device_id "
            "JOIN main.devices current ON current.id=b.device_id AND current.category=old.category "
            "AND current.name=old.name AND current.part_number=old.part_number").fetchall()

    def _superseded_called_device_ids(self):
        """Hide unused revisions of a called device while keeping their IDs available to undo."""
        revisions = self._called_device_revision_pairs()
        if not revisions:
            return set()
        used = self.used_project_device_ids()
        return {old for old, current in revisions if current in used and old not in used}

    def called_device_is_read_only(self, device_id):
        return device_id in self._locked_called_devices

    def synced_conflict_ids(self):
        conflicts = set()
        for did, name, number in self.conn.execute(
                "SELECT d.id,d.name,d.part_number FROM glib.device_sync_conflicts c "
                "JOIN glib.devices d ON d.id=c.device_id "
                "WHERE EXISTS (SELECT 1 FROM glib.project_device_sync s WHERE s.global_id=d.id)"):
            base = device_identity.base_name(name)
            if base == name:
                continue
            originals = self.conn.execute(
                "SELECT id FROM glib.devices WHERE name=? AND part_number=?", (base, number)).fetchall()
            if originals:
                digest = device_identity.definition(self, self._device_library_rows(did, "glib"))
                if all(device_identity.definition(self, self._device_library_rows(r[0], "glib")) != digest
                       for r in originals):
                    conflicts.add(did)
        return conflicts

    @staticmethod
    def _called_revision(rows):
        def encode(value):
            if isinstance(value, bytes):
                return {"sha256": hashlib.sha256(value).hexdigest()}
            raise TypeError(type(value).__name__)
        return hashlib.sha256(json.dumps(rows, sort_keys=True, default=encode).encode()).hexdigest()

    def _called_device_receipt(self, device_id):
        key = self.get_setting(self.CALLED_PROJECT_KEY)
        if not key:
            return None
        return self.conn.execute(
            "SELECT s.global_id,s.revision,s.project_name "
            "FROM glib.project_device_sync s "
            "JOIN (SELECT DISTINCT device_id FROM main.project_device_origins) o ON o.device_id=s.device_id "
            "JOIN glib.devices g ON g.id=s.global_id WHERE s.project_key=? AND s.device_id=?",
            (key, device_id)).fetchone()

    def called_device_library_target(self, device_id):
        """Return the synchronized editable device, including conflict copies."""
        receipt = self._called_device_receipt(device_id)
        return receipt["global_id"] if receipt else None

    def device_definition_edit_target(self, device_id):
        """Find the General Library source of a portable project copy."""
        if not device_id or self._is_global(device_id):
            return device_id
        target = self.called_device_library_target(device_id)
        if target is not None:
            return target
        installation = self.conn.execute(
            "SELECT value FROM glib.settings WHERE key='library/installation_key'").fetchone()
        origins = self.conn.execute(
            "SELECT o.identity, g.id, g.category, g.name, g.part_number "
            "FROM main.project_device_origins o JOIN glib.devices g ON g.id=o.global_id "
            "WHERE o.device_id=?", (device_id,)).fetchall()
        candidates = set()
        for source in origins:
            try:
                identity = json.loads(source["identity"])
            except (ValueError, TypeError):
                continue
            if not isinstance(identity, list):
                continue
            definition = [source["category"], source["name"], source["part_number"]]
            if identity == definition or (installation and identity[:4] == [installation["value"], *definition]):
                candidates.add(source["id"])
        return next(iter(candidates)) if len(candidates) == 1 else device_id

    def _called_project_name_changed(self, receipt, rows):
        name = rows["devices"][0]["name"]
        if receipt["project_name"] is not None:
            return receipt["project_name"] != name
        return receipt["revision"] != self._called_revision(rows)

    @staticmethod
    def _release_archive_name_matches(name, original):
        return re.fullmatch(re.escape(original) + r"（本机旧版[0-9]*）", name) is not None

    def _recover_release_archived_references(self):
        """Repair archive names copied into a project by older library updates."""
        installation = self.conn.execute(
            "SELECT value FROM glib.settings WHERE key='library/installation_key'").fetchone()
        if not installation:
            return
        origins = self.conn.execute(
            "SELECT o.device_id, o.identity, d.name, d.part_number, g.name AS archive_name "
            "FROM main.project_device_origins o "
            "JOIN main.devices d ON d.id=o.device_id "
            "JOIN glib.devices g ON g.id=o.global_id AND g.part_number=d.part_number "
            "WHERE g.name GLOB '*（本机旧版*）' ORDER BY o.device_id"
        ).fetchall()
        for origin in origins:
            try:
                key, _, original, part_number = json.loads(origin["identity"])
            except (ValueError, TypeError):
                continue
            archived = origin["archive_name"]
            name = origin["name"]
            if (key != installation["value"] or not isinstance(original, str)
                    or part_number != origin["part_number"]
                    or not self._release_archive_name_matches(archived, original)):
                continue
            if name not in (original, archived):
                duplicate = self.conn.execute(
                    "SELECT 1 FROM glib.device_sync_conflicts c JOIN glib.devices g "
                    "ON g.id=c.device_id WHERE c.original_name=? AND g.name=? AND g.part_number=?",
                    (archived, name, part_number)).fetchone()
                if not duplicate:
                    continue
            device_id = origin["device_id"]
            rows = self._device_library_rows(device_id, "main")
            device = rows["devices"][0]
            device["name"] = original
            connectors = rows["connectors"]
            renamed_connector = None
            if device["category"] == "terminal" and len(connectors) == 1:
                connector = connectors[0]
                if (connector["model"] == connector["plug_no"]
                        and connector["model"] in (name, archived)
                        and connector["model"] != original):
                    connector["model"] = connector["plug_no"] = original
                    renamed_connector = connector["id"]
            match = self._find_existing_project_device(rows, "glib")
            if not match:
                continue
            if renamed_connector is not None:
                self.conn.execute("UPDATE main.connectors SET model=?, plug_no=? WHERE id=?",
                                  (original, original, renamed_connector))
            if name != original:
                self.conn.execute("UPDATE main.devices SET name=? WHERE id=?", (original, device_id))
            self._accept_called_device(device_id, match["devices"][device_id], rows)

    def _refresh_called_device_names(self, global_id=None, *, previous_name=None):
        """更新工程内的可移植副本名称，保留图纸引用的本地 ID。"""
        key = self.get_setting(self.CALLED_PROJECT_KEY)
        if not key:
            return
        sql = (
            "SELECT d.id AS device_id, d.name AS embedded_name, g.id AS global_id, "
            "g.name AS local_name, s.project_name, s.revision, g.category='terminal' AND EXISTS ("
            "  SELECT 1 FROM glib.connectors c WHERE c.device_id=g.id "
            "  AND c.model=g.name AND c.plug_no=g.name"
            ") AS fixed_terminal FROM glib.project_device_sync s "
            "JOIN main.devices d ON d.id=s.device_id "
            "JOIN glib.devices g ON g.id=s.global_id "
            "JOIN (SELECT DISTINCT device_id FROM main.project_device_origins) o ON o.device_id=s.device_id "
            "WHERE s.project_key=? AND (d.name<>g.name OR s.project_name IS NOT d.name)"
        )
        args = (key,)
        if global_id is not None:
            sql += " AND s.global_id=?"
            args += (global_id,)
        for receipt in self.conn.execute(sql, args).fetchall():
            device_id, source_id = receipt["device_id"], receipt["global_id"]
            embedded_name, name = receipt["embedded_name"], receipt["local_name"]
            if embedded_name == name:
                self.conn.execute(
                    "UPDATE glib.project_device_sync SET project_name=? "
                    "WHERE project_key=? AND device_id=?", (name, key, device_id))
                continue
            if previous_name is None and self._release_archive_name_matches(name, embedded_name):
                continue
            rows = self._device_library_rows(device_id, "main")
            legacy_local_rename = receipt["project_name"] is None and embedded_name == previous_name
            if not legacy_local_rename and self._called_project_name_changed(receipt, rows):
                continue
            if receipt["fixed_terminal"]:
                self._rename_fixed_terminal_connector("main", device_id, name, global_id=source_id)
            self.conn.execute("UPDATE main.devices SET name=? WHERE id=?", (name, device_id))
            self._accept_called_device(device_id, source_id)

    def _accept_called_device(self, device_id, global_id, rows=None):
        key = self.get_setting(self.CALLED_PROJECT_KEY)
        if not key:
            key = uuid4().hex
            self.conn.execute("INSERT INTO main.settings(key,value) VALUES(?,?)",
                              (self.CALLED_PROJECT_KEY, key))
        rows = rows or self._device_library_rows(device_id, "main")
        self.conn.execute(
            "INSERT OR REPLACE INTO glib.project_device_sync "
            "(project_key, device_id, global_id, revision, project_name) VALUES(?,?,?,?,?)",
            (key, device_id, global_id, self._called_revision(rows), rows["devices"][0]["name"]))

    def _initialize_called_device_access(self):
        if self.library_ready("global"):
            with self.conn:
                self._recover_release_archived_references()
        locked = self.called_device_ids()
        for device_id in sorted(locked):
            if self._called_device_receipt(device_id):
                continue
            rows = self._device_library_rows(device_id, "main")
            match = self._find_existing_project_device(rows, "glib")
            if match and self.library_ready("global"):
                with self.conn:
                    self._accept_called_device(device_id, match["devices"][device_id], rows)
        self._locked_called_devices = {did for did in locked if not self._called_device_receipt(did)}
        with self.conn:
            self._refresh_called_device_names()
        if self.library_ready("global"):
            self._restore_missing_manual_layouts()
        self.conn.create_function("called_device_locked", 1, self.called_device_is_read_only)
        for table, device in (
                ("devices", "{row}.id"),
                ("connectors", "{row}.device_id"),
                ("pins", "(SELECT device_id FROM main.connectors WHERE id={row}.connector_id)"),
                ("attachments", "{row}.device_id")):
            for action, refs in (("INSERT", ("NEW",)), ("UPDATE", ("OLD", "NEW")),
                                 ("DELETE", ("OLD",))):
                condition = " OR ".join(f"called_device_locked({device.format(row=row)})"
                                        for row in refs)
                self.conn.execute(
                    f"CREATE TEMP TRIGGER IF NOT EXISTS protect_called_{table}_{action} "
                    f"BEFORE {action} ON main.{table} WHEN {condition} "
                    "BEGIN SELECT RAISE(ABORT, '通用库调用零部件尚未同步，定义为只读'); END")

    def called_device_sync_plan(self):
        """Only import missing portable parts and real name + material conflicts."""
        called = self.called_device_ids()
        pairs = {tuple(row) for row in self.conn.execute("SELECT name, part_number FROM glib.devices")}
        candidates = called - self._superseded_called_device_ids()
        used = pairs.copy()
        plan = []
        for device_id in sorted(candidates):
            rows = self._device_library_rows(device_id, "main")
            device = rows["devices"][0]
            name, number = device["name"], device["part_number"]
            receipt = self._called_device_receipt(device_id)
            revision = self._called_revision(rows)
            resolved = device_identity.resolve(self, rows, used)
            if resolved is None:
                continue
            target, label, conflict = resolved
            if target is not None:
                if receipt and receipt["global_id"] == target and receipt["revision"] == revision:
                    continue
            elif not receipt and self._previously_deleted_source(device_id):
                continue
            if target is None:
                used.add((label, number))
            plan.append(_CalledDeviceSyncEntry(device_id, revision, name, label, target, number, conflict))
        return plan

    def _previously_deleted_source(self, device_id):
        """Old installs kept receipts after deleting a library row."""
        return self.conn.execute(
            "SELECT 1 FROM glib.project_device_sync s LEFT JOIN glib.devices g ON g.id=s.global_id "
            "WHERE s.project_key=? AND s.device_id=? AND g.id IS NULL",
            (self.get_setting(self.CALLED_PROJECT_KEY), device_id)).fetchone() is not None

    def sync_called_devices(self, plan, gallery_store):
        """Sync approved definitions without changing any drawing or device references."""
        if not plan:
            return
        if not self.library_ready("global"):
            raise ValueError(i18n.tr("目标设备库不可用（文件不存在或只读）。"))
        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            current = {entry.device_id: entry for entry in self.called_device_sync_plan()}
            if any(current.get(entry.device_id) != entry for entry in plan):
                raise ValueError(i18n.tr("零部件或通用设备库已变化，请重新检查后同步。"))
            custom = self._read_global_custom_categories()
            project_custom = self._read_custom_categories()
            used = {tuple(r) for r in self.conn.execute("SELECT name,part_number FROM glib.devices")}
            for entry in plan:
                device_id, target = entry.device_id, entry.target
                name, new_name = entry.project_name, entry.new_name
                rows = self._device_library_rows(device_id, "main")
                if target is None:
                    # Earlier entries in the same import may already have installed this definition.
                    target, new_name, conflict = device_identity.resolve(self, rows, used)
                if target is None:
                    self._sync_called_gallery(rows, gallery_store)
                    target = self._copy_definition_to_global(rows, new_name)
                    used.add((new_name, entry.part_number))
                    if conflict:
                        self.conn.execute("INSERT OR REPLACE INTO glib.device_sync_conflicts VALUES(?,?)",
                                          (target, device_identity.base_name(name)))
                    category = rows["devices"][0]["category"]
                    if category in project_custom:
                        custom.setdefault(category, project_custom[category])
                self._accept_called_device(device_id, target, rows)
            self.conn.execute("INSERT OR REPLACE INTO glib.settings(key,value) VALUES(?,?)",
                (self.CUSTOM_CATEGORY_KEY, json.dumps(custom, ensure_ascii=False)))
        self._locked_called_devices.difference_update(entry.device_id for entry in plan)
        with self.conn:
            self._refresh_called_device_names()

    def _copy_definition_to_global(self, rows, name):
        device = rows["devices"][0]
        devices = self._insert_snapshot_rows("devices", [device], schema="glib")
        connectors = self._insert_snapshot_rows("connectors", rows["connectors"],
                                               ("device_id", devices), schema="glib")
        pins = self._insert_snapshot_rows("pins", rows["pins"],
                                         ("connector_id", connectors), schema="glib")
        attachments = self._insert_snapshot_rows("attachments", rows["attachments"],
            ("device_id", devices), schema="glib", connectors=connectors)
        self._restore_device_json_refs(
            dict(devices=devices, connectors=connectors, pins=pins, attachments=attachments),
            definitions_only=True, schema="glib")
        device_id = devices[device["id"]]
        if device["name"] != name:
            self._rename_fixed_terminal_connector("glib", device_id, name)
            self.conn.execute("UPDATE glib.devices SET name=? WHERE id=?", (name, device_id))
        return device_id

    def _merge_release_library(self, path):
        """Install new definitions alongside local data, keeping old device IDs valid."""
        with open(path, "rb") as package:
            signature = hashlib.file_digest(package, "sha256").hexdigest()
        key = "library/release_signature_v2"
        previous = self.conn.execute("SELECT value FROM glib.settings WHERE key=?", (key,)).fetchone()
        if previous and previous["value"] == signature:
            return
        self.conn.execute("ATTACH DATABASE ? AS release_lib", (path,))
        try:
            with self.conn:
                # Claim the writable destination before inspecting its devices.
                self.conn.execute("INSERT OR IGNORE INTO glib.settings(key,value) VALUES(?, '')", (key,))
                prior = self.conn.execute("SELECT value FROM glib.settings WHERE key=?", (key,)).fetchone()
                if prior["value"] == signature:
                    return
                for record in self.conn.execute("SELECT id,name,part_number FROM release_lib.devices ORDER BY id"):
                    did, name, number = record
                    if device_identity.base_name(name) != name or re.search(r"（本机旧版[0-9]*）$", name):
                        continue
                    incoming = self._device_library_rows(did, "release_lib")
                    digest = device_identity.definition(self, incoming)
                    pair = (name, number)
                    prior_source = self.conn.execute(
                        "SELECT digest,device_id FROM glib.release_sources WHERE name=? AND part_number=?", pair
                    ).fetchone()
                    if prior_source and prior_source["digest"] == digest:
                        continue
                    existing = [r[0] for r in self.conn.execute(
                        "SELECT id FROM glib.devices WHERE name=? AND part_number=? ORDER BY id", pair)]
                    target = next((i for i in existing if device_identity.definition(
                        self, self._device_library_rows(i, "glib")) == digest), None)
                    deleted = self.conn.execute(
                        "SELECT 1 FROM glib.deleted_definitions WHERE name=? AND part_number=?", pair
                    ).fetchone()
                    if target is None and not deleted:
                        # Only a known previous release of this exact pair may be archived.
                        # With no provenance a same-name user device must be left alone.
                        previous_id = prior_source["device_id"] if prior_source else None
                        if previous_id in existing:
                            counter = 1
                            while True:
                                suffix = "本机旧版" if counter == 1 else f"本机旧版{counter}"
                                archived = f"{name}（{suffix}）"
                                if not self.conn.execute("SELECT 1 FROM glib.devices WHERE name=?", (archived,)).fetchone():
                                    break
                                counter += 1
                            self._rename_fixed_terminal_connector("glib", previous_id, archived)
                            self.conn.execute("UPDATE glib.devices SET name=? WHERE id=?", (archived, previous_id))
                            target = self._copy_definition_to_global(incoming, name)
                        elif not existing and previous_id is None:
                            target = self._copy_definition_to_global(incoming, name)
                    self.conn.execute("INSERT OR REPLACE INTO glib.release_sources VALUES(?,?,?,?)",
                                      (name, number, digest, target))
                row = self.conn.execute("SELECT value FROM release_lib.settings WHERE key=?",
                                        (self.CUSTOM_CATEGORY_KEY,)).fetchone()
                if row:
                    custom = json.loads(row["value"] or "{}")
                    custom.update(self._read_global_custom_categories())
                    self.conn.execute("INSERT OR REPLACE INTO glib.settings VALUES(?,?)",
                                      (self.CUSTOM_CATEGORY_KEY, json.dumps(custom, ensure_ascii=False)))
                self.conn.execute("UPDATE glib.settings SET value=? WHERE key=?", (signature, key))
        finally:
            self.conn.execute("DETACH DATABASE release_lib")

    def _sync_called_gallery(self, rows, gallery_store):
        from .gallery import is_gallery_file
        for name, data in self._called_gallery_assets(rows):
            if is_gallery_file(name):
                gallery_store.add_bytes(name, data, source=i18n.tr("项目调用零部件同步"))

    def _called_gallery_assets(self, rows):
        from .gallery import type_of_name

        has_layout_source = any(a["filename"].startswith(self.GALLERY_LAYOUT_PREFIX)
                                for a in rows["attachments"])
        for asset in rows["attachments"]:
            name = asset["filename"]
            if name.startswith(self.GALLERY_LAYOUT_PREFIX):
                name = name[len(self.GALLERY_LAYOUT_PREFIX):]
                # 新版内部 STP 副本压缩存储，恢复为标准 STEP 后再同步、计算哈希。
                if type_of_name(name) == "stp" and (asset["data"] or b"").startswith(b"\x1f\x8b"):
                    yield name, gzip.decompress(asset["data"])
                    continue
            elif name.startswith(self.GALLERY_CONNECTOR_PREFIX):
                connector, sep, name = name[len(self.GALLERY_CONNECTOR_PREFIX):].partition("__")
                if not sep or not connector.isdecimal():
                    continue
            elif name.startswith("__cabinet_layout__"):
                if has_layout_source:
                    continue
                name = name[len("__cabinet_layout__"):]
                # 旧项目只有渲染预览，不能将其当作导入的原图。
                if name.startswith(("__dxf__", "__stp__", "__manual__")):
                    continue
            else:
                # 普通附件属于零部件，不能仅凭扩展名当作图库原图同步。
                continue
            if asset["data"]:
                yield name, asset["data"]
        # 插头 image 可能只是 DXF 渲染预览，仅同步上方明确保存的原文件。

    def _restore_project_devices(self):
        """将工程保存的设备定义纳入项目设备库，并重新绑定工程引用。"""
        referenced = self._project_device_ids()
        if not referenced:
            return
        ids = {table: {} for table in _GLOBAL_SEQ_TABLES}
        with self.conn:
            for device_id in sorted(referenced):
                snapshot = self.conn.execute(
                    "SELECT data FROM project_device_snapshots WHERE device_id=?",
                    (device_id,)).fetchone()
                if snapshot is None:
                    continue
                rows = json.loads(snapshot["data"])
                for table, mapping in self._embed_device_rows(rows).items():
                    ids[table].update(mapping)
                self.conn.execute(
                    "DELETE FROM project_device_snapshots WHERE device_id=?", (device_id,))
            if not ids["devices"]:
                return
            for old, new in ids["devices"].items():
                self.conn.execute("UPDATE project_parts SET device_id=? WHERE device_id=?",
                                  (new, old))
                if self._columns("cabinet_layout_items"):
                    self.conn.execute(
                        "UPDATE cabinet_layout_items SET device_id=? WHERE device_id=?", (new, old))
            for old, new in ids["connectors"].items():
                self.conn.execute(
                    "UPDATE project_parts SET connector_id=? WHERE connector_id=?", (new, old))
                for table in ("cabinet_holes", "cabinet_layout_items"):
                    if "part_id" in self._columns(table):
                        self.conn.execute(
                            f"UPDATE {table} SET part_id=? WHERE part_id=?", (-new, -old))
            self._restore_device_json_refs(ids)

    def _restore_device_json_refs(self, ids, *, definitions_only=False, schema="main"):
        def update_json(table, key, row_id, field, raw, keyed=False):
            try:
                original = json.loads(raw)
                if keyed:
                    updated = self._remap_snapshot_refs({field: original}, ids)[field]
                else:
                    updated = self._remap_snapshot_refs(original, ids)
            except (TypeError, ValueError):
                return
            if updated != original:
                self.conn.execute(f"UPDATE {schema}.{table} SET {field}=? WHERE {key}=?",
                                  (json.dumps(updated, ensure_ascii=False), row_id))

        for table, fields in (("devices", ("symbol", "connector_symbols")),
                              ("connectors", ("symbol",))):
            for row_id in ids[table].values():
                row = self.conn.execute(
                    f"SELECT {', '.join(fields)} FROM {schema}.{table} WHERE id=?",
                    (row_id,)).fetchone()
                for field in fields:
                    update_json(table, "id", row_id, field, row[field],
                                keyed=field == "connector_symbols")
        if definitions_only:
            return
        for table in ("pages", "page_archives"):
            for row in self.conn.execute(f"SELECT id, elements, wires FROM {table}").fetchall():
                for field in ("elements", "wires"):
                    update_json(table, "id", row["id"], field, row[field])
        for row in self.conn.execute(
                "SELECT id, pin_remarks FROM project_parts WHERE pin_remarks <> '{}'").fetchall():
            update_json("project_parts", "id", row["id"], "pin_remarks", row["pin_remarks"],
                        keyed=True)
        harness = self.get_setting("harness_state")
        if harness:
            update_json("settings", "key", "harness_state", "value", harness)

    # ---------- 工程设置 / 项目模式（有柜子 / 无柜子项目） ----------
    PROJECT_MODE_KEY = "project/mode"
    NONE_CABINET_ID_KEY = "project/none_cabinet_id"
    NONE_CABINET_NAME = "无柜子项目"

    def get_setting(self, key, default=None):
        row = self.conn.execute(
            "SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row is not None else default

    def set_setting(self, key, value):
        """写工程设置；value 为 None 时删除该键。"""
        if value is None:
            self.conn.execute("DELETE FROM settings WHERE key=?", (key,))
        else:
            self.conn.execute(
                "INSERT INTO settings(key, value) VALUES(?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))
        self.conn.commit()

    def get_none_cabinet_id(self):
        """无柜子项目的柜子 id；对应柜子已不存在时清除记录并返回 None。"""
        raw = self.get_setting(self.NONE_CABINET_ID_KEY)
        if raw is None or str(raw).strip() == "":
            return None
        try:
            cabinet_id = int(raw)
        except (TypeError, ValueError):
            self.set_setting(self.NONE_CABINET_ID_KEY, None)
            return None
        row = self.conn.execute(
            "SELECT id FROM cabinets WHERE id=?", (cabinet_id,)).fetchone()
        if row is None:
            self.set_setting(self.NONE_CABINET_ID_KEY, None)
            return None
        return cabinet_id

    def has_regular_cabinet(self):
        none_id = self.get_none_cabinet_id()
        return any(c["id"] != none_id for c in self.list_cabinets())

    def get_project_mode(self):
        return "none" if self.get_none_cabinet_id() is not None else "cabinet"

    def create_none_cabinet(self):
        """创建无柜子项目（本质是一个名为“无柜子项目”的柜子，自动生成图纸）。

        已有普通柜子时返回 None（两者互斥）；已存在无柜子项目时返回其 id。
        """
        if self.has_regular_cabinet():
            return None
        existing = self.get_none_cabinet_id()
        if existing is not None:
            return existing
        n = self.conn.execute("SELECT COUNT(*) c FROM cabinets").fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO cabinets(name, code, remark, attrs, symbol, sort_order) "
            "VALUES(?,?,?,?,?,?)", (self.NONE_CABINET_NAME, "", "", "", "", n))
        cabinet_id = cur.lastrowid
        self.conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)",
                          (self.NONE_CABINET_ID_KEY, str(cabinet_id)))
        self.conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)",
                          (self.PROJECT_MODE_KEY, "none"))
        self.conn.commit()
        # 无柜子项目也要有图纸导航与默认页面（与普通柜子一致）
        self._ensure_cabinet_assets(cabinet_id)
        return cabinet_id

    def set_project_mode(self, mode):
        if str(mode) == "none":
            if self.create_none_cabinet() is None:
                # 已有普通柜子，不能切换为无柜子项目
                self.set_setting(self.PROJECT_MODE_KEY, "cabinet")
            return
        self.set_setting(self.PROJECT_MODE_KEY, "cabinet")

    def migrate_orphan_parts(self):
        """把 cabinet_id 为空的遗留零部件迁入普通柜子或无柜子项目。"""
        orphans = self.conn.execute(
            "SELECT COUNT(*) c FROM project_parts WHERE cabinet_id IS NULL").fetchone()["c"]
        if not orphans:
            return
        none_id = self.get_none_cabinet_id()
        if self.has_regular_cabinet():
            target = next(c["id"] for c in self.list_cabinets() if c["id"] != none_id)
        else:
            target = self.create_none_cabinet()
        if target is None:
            return
        self.conn.execute(
            "UPDATE project_parts SET cabinet_id=?, mounting='cabinet' "
            "WHERE cabinet_id IS NULL", (target,))
        self.conn.commit()

    # ---------- 柜子（顶层组织，本身也是零部件） ----------
    def list_cabinets(self):
        rows = self.conn.execute(
            "SELECT * FROM cabinets ORDER BY sort_order, id").fetchall()
        return [dict(r) for r in rows]

    def get_cabinet(self, cabinet_id):
        row = self.conn.execute("SELECT * FROM cabinets WHERE id=?", (cabinet_id,)).fetchone()
        return dict(row) if row else None

    def update_cabinet_size(self, cabinet_id, w=None, h=None, d=None, name=None):
        """柜体外形尺寸（mm）与名称；只更新传入的字段。"""
        fields = {}
        if w is not None:
            fields["w"] = float(w)
        if h is not None:
            fields["h"] = float(h)
        if d is not None:
            fields["d"] = float(d)
        if name is not None:
            fields["name"] = name
        if not fields:
            return
        sql = "UPDATE cabinets SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE id=?"
        self.conn.execute(sql, list(fields.values()) + [cabinet_id])
        self.conn.commit()

    def get_cabinet_attrs(self, cabinet):
        text = (cabinet or {}).get("attrs") or ""
        result = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if "=" in line:
                key, val = line.split("=", 1)
                result.append((key.strip(), val.strip()))
            else:
                result.append((line, ""))
        return result

    def cabinet_name_exists(self, name, exclude_id=None):
        """柜子名称是否已被占用（名称不可重复）。"""
        n = str(name or "").strip()
        if not n:
            return False
        row = self.conn.execute(
            "SELECT COUNT(*) c FROM cabinets WHERE name=? AND id!=?",
            (n, exclude_id if exclude_id is not None else -1)).fetchone()
        return bool(row["c"])

    def create_cabinet(self, name, code="", remark="", attrs="", symbol="", device_id=None,
                       pin_remarks=None, text_color=""):
        """新建柜子：自动创建图纸文件夹（含"零部件说明"子文件夹与默认页面）。

        device_id：设备库中 category='cabinet' 的柜体设备（从设备库调用现有柜子，
        柜子的重载/多针插头等接口都定义在该设备上，与普通零部件的插头机制一致）。
        名称不可重复：重复时返回 None，由界面提示。
        """
        if self.cabinet_name_exists(name):
            return None
        if device_id:
            with self.conn:
                ref = self.project_device_reference(
                    device_id=device_id, pin_remarks=decode_point_remarks(pin_remarks))
            device_id, pin_remarks = ref["device_id"], ref["pin_remarks"]
        n = self.conn.execute("SELECT COUNT(*) c FROM cabinets").fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO cabinets(name, code, remark, attrs, symbol, sort_order) VALUES(?,?,?,?,?,?)",
            (name, code, remark, attrs, symbol, n))
        cabinet_id = cur.lastrowid
        self.conn.commit()
        self._ensure_cabinet_assets(cabinet_id)
        self._ensure_cabinet_device(cabinet_id, device_id=device_id)
        self._ensure_default_page_dividers()
        self._save_cabinet_annotations(cabinet_id, remark, pin_remarks, text_color)
        return cabinet_id

    def _ensure_cabinet_device(self, cabinet_id, device_id=None):
        """确保柜本体 project_part 关联到设备库中已存在的柜体设备。

        device_id 显式指定时直接关联（新建柜子时从零件库调用的柜子设备）；
        未指定时沿用已关联的柜体设备。**不再自动创建虚拟柜体设备** ——
        柜子必须引用零件库中的柜子，其端子/插头与柜体设备本身匹配。
        """
        cab = self.get_cabinet(cabinet_id)
        if cab is None:
            return None
        part_row = self.conn.execute(
            "SELECT id, device_id FROM project_parts WHERE kind='cabinet' "
            "AND cabinet_id=? AND link_cabinet_id=? LIMIT 1",
            (cabinet_id, cabinet_id)).fetchone()
        if part_row is None:
            self._ensure_cabinet_assets(cabinet_id)
            part_row = self.conn.execute(
                "SELECT id, device_id FROM project_parts WHERE kind='cabinet' "
                "AND cabinet_id=? AND link_cabinet_id=? LIMIT 1",
                (cabinet_id, cabinet_id)).fetchone()
        if part_row is None:
            return None
        # 显式指定设备库柜体设备：直接关联
        if device_id:
            dev = self.get_device_full(device_id)
            if dev and dev.get("category") == "cabinet":
                previous = part_row["device_id"]
                if previous and previous != device_id:
                    schema = "glib" if self._is_global(previous) else "main"
                    connectors = self.conn.execute(
                        f"SELECT id FROM {schema}.connectors WHERE device_id=?",
                        (previous,)).fetchall()
                    for connector in connectors:
                        self._clear_cabinet_connector_refs(connector["id"], cabinet_id)
                self.conn.execute(
                    "UPDATE project_parts SET device_id=? WHERE id=?",
                    (device_id, part_row["id"]))
                self.conn.commit()
                return device_id
        did = part_row["device_id"]
        if did:
            dev = self.get_device_full(did)
            if dev and dev.get("category") == "cabinet":
                # 仅当该设备被本柜独占（其他柜本体没引用）时才同步改名，避免误改共享设备
                refs = self.conn.execute(
                    "SELECT COUNT(*) c FROM project_parts WHERE kind='cabinet' AND device_id=?",
                    (did,)).fetchone()["c"]
                if (refs <= 1 and not self._is_global(did) and did not in self.called_device_ids()
                        and dev.get("name") != cab["name"]):
                    self.update_device(did, name=cab["name"])
                return did
        # 旧工程兼容：设备库已有同名柜体设备时自动关联；否则留空，
        # 由用户在柜子属性里从零件库选择柜子（不再凭空生成设备库内容）。
        for dev in self.list_devices(""):
            if dev.get("category") == "cabinet" and dev.get("name") == cab["name"]:
                with self.conn:
                    selected = self.project_device_reference(device_id=dev["id"])["device_id"]
                    self.conn.execute(
                        "UPDATE project_parts SET device_id=? WHERE id=?",
                        (selected, part_row["id"]))
                return selected
        return None

    def _ensure_cabinet_assets(self, cabinet_id):
        """补齐柜子的图纸文件夹、零部件说明文件夹、默认页面与“柜本体”零部件。"""
        cab = self.get_cabinet(cabinet_id)
        if cab is None:
            return
        folders = {f["id"]: f for f in self.list_folders()}
        fid = cab.get("folder_id")
        if not fid or fid not in folders:
            fid = self.create_folder(cab["name"], kind="cabinet", cabinet_id=cabinet_id)
        elif folders[fid]["name"] != cab["name"]:
            self.rename_folder(fid, cab["name"])
        doc = cab.get("doc_folder_id")
        if not doc or doc not in folders or folders[doc].get("parent_id") != fid:
            doc = self.create_folder(PARTS_DOC_FOLDER, parent_id=fid,
                                     kind="parts_doc", cabinet_id=cabinet_id)
        self.conn.execute("UPDATE cabinets SET folder_id=?, doc_folder_id=? WHERE id=?",
                          (fid, doc, cabinet_id))
        self.conn.commit()
        if not self.list_pages_in(fid):
            self.create_page(fid, "01 主电路")
        if not self.list_pages_in(doc):
            self.create_page(doc, "零部件说明")
        row = self.conn.execute(
            "SELECT id FROM project_parts WHERE kind='cabinet' AND cabinet_id=? "
            "AND link_cabinet_id=? LIMIT 1", (cabinet_id, cabinet_id)).fetchone()
        if row is None:
            self.create_project_part(cab["name"], cabinet_id, "cabinet",
                                     kind="cabinet", link_cabinet_id=cabinet_id,
                                     remark=cab.get("remark") or "")

    def update_cabinet(self, cabinet_id, name=None, code=None, remark=None, attrs=None,
                       symbol=None, device_id=None, pin_remarks=None, text_color=None):
        if device_id:
            with self.conn:
                ref = self.project_device_reference(
                    device_id=device_id,
                    pin_remarks=None if pin_remarks is None else decode_point_remarks(pin_remarks))
            device_id, pin_remarks = ref["device_id"], ref["pin_remarks"]
        fields = {}
        if name is not None:
            fields["name"] = name
        if code is not None:
            fields["code"] = code
        if remark is not None:
            fields["remark"] = remark
        if attrs is not None:
            fields["attrs"] = attrs
        if symbol is not None:
            fields["symbol"] = symbol
        if fields:
            sql = "UPDATE cabinets SET " + ", ".join(f"{k}=?" for k in fields) + " WHERE id=?"
            self.conn.execute(sql, list(fields.values()) + [cabinet_id])
            self.conn.commit()
        self._ensure_cabinet_assets(cabinet_id)
        self._ensure_cabinet_device(cabinet_id, device_id=device_id)
        if any(value is not None for value in (remark, pin_remarks, text_color, device_id)):
            self._save_cabinet_annotations(cabinet_id, remark, pin_remarks, text_color)
        if name is not None:
            self.conn.execute(
                "UPDATE project_parts SET name=? WHERE kind='cabinet' AND cabinet_id=? "
                "AND link_cabinet_id=?", (name, cabinet_id, cabinet_id))
            # 仅同步本柜独占的柜体设备名，避免误改多个柜子共享的设备库型号
            self.conn.execute(
                "UPDATE devices SET name=? WHERE category='cabinet' AND name!=? "
                "AND id NOT IN (SELECT device_id FROM project_device_origins) AND id IN ("
                "SELECT device_id FROM project_parts WHERE kind='cabinet' "
                "AND cabinet_id=? AND link_cabinet_id=?) AND id IN ("
                "SELECT device_id FROM project_parts WHERE kind='cabinet' "
                "GROUP BY device_id HAVING COUNT(*)=1)",
                (name, name, cabinet_id, cabinet_id))
            self.conn.commit()

    def _save_cabinet_annotations(self, cabinet_id, remark, pin_remarks, text_color):
        body = self.get_cabinet_body_part(cabinet_id)
        if body is None:
            return
        with self.conn:
            if remark is not None:
                self.conn.execute(
                    "UPDATE project_parts SET remark=? WHERE kind='cabinet' AND link_cabinet_id=?",
                    (remark, cabinet_id))
            if pin_remarks is not None:
                self.conn.execute(
                    "UPDATE project_parts SET pin_remarks=? WHERE id=?",
                    (json.dumps(decode_point_remarks(pin_remarks), ensure_ascii=False), body["id"]))
            if text_color is not None:
                self.conn.execute("UPDATE project_parts SET text_color=? WHERE id=?",
                                  (text_color, body["id"]))
            self._snapshot_project_device_if_needed(body["device_id"])

    def delete_cabinet(self, cabinet_id):
        """删除柜子：只清理项目侧数据（零部件、柜本体引用、分界线与图纸文件夹）。

        设备库中的柜体设备只是被本项目零部件“调用”，删除柜子绝不删除设备库内容。
        """
        was_none_cabinet = (cabinet_id is not None
                            and self.get_none_cabinet_id() == cabinet_id)
        parts = self.conn.execute(
            "SELECT id FROM project_parts WHERE cabinet_id=? OR link_cabinet_id=?",
            (cabinet_id, cabinet_id)).fetchall()
        for r in parts:
            self.delete_project_part(r["id"])
        self.conn.execute("DELETE FROM page_dividers WHERE cabinet_id=?", (cabinet_id,))
        # 柜子的零部件文件夹随之删除（零部件已在上方删除）
        self.conn.execute("DELETE FROM folders WHERE kind='part' AND cabinet_id=?",
                          (cabinet_id,))
        cab = self.get_cabinet(cabinet_id)
        if cab:
            # 收集柜子图纸文件夹（含子文件夹）下的全部页面，页面级数据必须一起清理，
            # 否则图中有内容（nets / 分界线 / 正式版记录）时删除会被外键/残留数据挡住。
            folder_ids = set()
            stack = [fid for fid in (cab.get("folder_id"), cab.get("doc_folder_id")) if fid]
            while stack:
                fid = stack.pop()
                if fid in folder_ids:
                    continue
                folder_ids.add(fid)
                stack.extend(r["id"] for r in self.conn.execute(
                    "SELECT id FROM folders WHERE parent_id=?", (fid,)).fetchall())
            page_ids = set()
            for fid in folder_ids:
                page_ids.update(r["id"] for r in self.conn.execute(
                    "SELECT id FROM pages WHERE folder_id=?", (fid,)).fetchall())
            for pid in page_ids:
                self.conn.execute("DELETE FROM nets WHERE page_id=?", (pid,))
                self.conn.execute("DELETE FROM page_dividers WHERE page_id=?", (pid,))
                self.conn.execute("DELETE FROM page_archives WHERE page_id=?", (pid,))
                self.conn.execute("DELETE FROM pages WHERE id=?", (pid,))
            for fid in folder_ids:
                self.conn.execute("DELETE FROM folders WHERE id=?", (fid,))
        self.conn.execute("DELETE FROM cabinets WHERE id=?", (cabinet_id,))
        if was_none_cabinet:
            # 删除无柜子项目：清除 id 记录并把项目模式写回有柜子
            self.conn.execute("DELETE FROM settings WHERE key=?",
                              (self.NONE_CABINET_ID_KEY,))
            self.conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)",
                              (self.PROJECT_MODE_KEY, "cabinet"))
        self.conn.commit()

    def get_cabinet_body_part(self, cabinet_id):
        row = self.conn.execute(
            "SELECT * FROM project_parts WHERE kind='cabinet' "
            "AND cabinet_id=? AND link_cabinet_id=? LIMIT 1",
            (cabinet_id, cabinet_id)).fetchone()
        return dict(row) if row else None

    def get_cabinet_body_device_id(self, cabinet_id):
        """柜本体在设备库中关联的柜体设备 id（柜子引用零部件据此展示点位）。"""
        return (self.get_cabinet_body_part(cabinet_id) or {}).get("device_id")

    def list_cabinet_drawing_parts(self, cabinet_id):
        """开孔图与柜内布局共用的柜内清单。柜本体的插头用负 ID 区分项目零件。"""
        if cabinet_id is None:
            return []
        parts = self.list_project_parts(cabinet_id=cabinet_id, mounting="cabinet")
        body = self.get_cabinet_body_part(cabinet_id) or {}
        parts = [part for part in parts if part["id"] != body.get("id")]
        device_id = body.get("device_id")
        if not device_id:
            return parts
        schema = "glib" if self._is_global(device_id) else "main"
        for index, connector in enumerate(self.conn.execute(
            f"SELECT id, plug_no, model FROM {schema}.connectors "
            "WHERE device_id=? ORDER BY sort_order, id", (device_id,)), 1):
            name = i18n.trf("{cab} · 插头 {plug}", cab=body.get("name") or "",
                            plug=connector["plug_no"] or index)
            parts.append({"id": -int(connector["id"]), "category": "cabinet_connector",
                          "name": name, "device_name": connector["model"] or "",
                          "connector_id": connector["id"], "cabinet_id": cabinet_id})
        return parts

    # ---------- 项目零部件（按柜子 + 柜内/柜外组织） ----------
    def list_project_parts(self, cabinet_id=None, mounting=None, search=""):
        """返回项目零部件（含设备型号/类别、所属柜子名、引用的柜子名，若指定了 connector 也带插头型号）。"""
        sql = ("SELECT p.*, d.part_number AS part_number, d.category AS category, "
               "d.name AS device_name, d.subcategory AS subcategory, "
               "c.name AS cabinet_name, lc.name AS link_cabinet_name, "
               "conn.model AS conn_model "
               "FROM project_parts p "
               f"LEFT JOIN {_ALL_DEVICES_SQL} d ON p.device_id = d.id "
               "LEFT JOIN cabinets c ON p.cabinet_id = c.id "
               "LEFT JOIN cabinets lc ON p.link_cabinet_id = lc.id "
               f"LEFT JOIN {_ALL_CONNECTORS_SQL} conn ON p.connector_id = conn.id ")
        where, args = [], []
        if cabinet_id is not None:
            where.append("p.cabinet_id = ?")
            args.append(cabinet_id)
        if mounting is not None:
            where.append("p.mounting = ?")
            args.append(mounting)
        kw = f"%{search.strip()}%"
        if search.strip():
            where.append("(p.name LIKE ? OR d.part_number LIKE ? OR c.name LIKE ?)")
            args.extend([kw, kw, kw])
        if where:
            sql += "WHERE " + " AND ".join(where) + " "
        sql += "ORDER BY p.cabinet_id, p.mounting, p.sort_order, p.id"
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def get_project_part(self, part_id):
        row = self.conn.execute(
            "SELECT p.*, d.part_number AS part_number, d.category AS category, "
            "d.name AS device_name, c.name AS cabinet_name, lc.name AS link_cabinet_name, "
            "conn.model AS conn_model "
            f"FROM project_parts p LEFT JOIN {_ALL_DEVICES_SQL} d ON p.device_id = d.id "
            "LEFT JOIN cabinets c ON p.cabinet_id = c.id "
            "LEFT JOIN cabinets lc ON p.link_cabinet_id = lc.id "
            f"LEFT JOIN {_ALL_CONNECTORS_SQL} conn ON p.connector_id = conn.id "
            "WHERE p.id=?",
            (part_id,)).fetchone()
        return dict(row) if row else None

    def project_part_siblings(self, part_id):
        """返回同柜、同安装位置、同文件夹的元件 ID，按列表顺序排列。"""
        part = self.conn.execute(
            "SELECT cabinet_id, mounting FROM project_parts WHERE id=?", (part_id,)).fetchone()
        if part is None:
            return []
        rows = self.conn.execute(
            "SELECT p.id, f.id AS folder_id FROM project_parts p "
            "LEFT JOIN folders f ON f.id = p.part_folder_id AND f.kind = 'part' "
            "AND f.cabinet_id IS p.cabinet_id AND f.mounting IS p.mounting "
            "WHERE p.cabinet_id IS ? AND p.mounting IS ? "
            "AND NOT (p.kind IS 'cabinet' AND p.link_cabinet_id IS p.cabinet_id) "
            "ORDER BY p.sort_order, p.id", (part["cabinet_id"], part["mounting"])).fetchall()
        current = next((row for row in rows if row["id"] == part_id), None)
        if current is None:
            return []
        return [row["id"] for row in rows if row["folder_id"] == current["folder_id"]]

    def move_project_part(self, part_id, step):
        """与同一列表分组中的相邻元件交换顺序。"""
        if step not in (-1, 1):
            return False
        with self.conn:
            ids = self.project_part_siblings(part_id)
            if part_id not in ids:
                return False
            index = ids.index(part_id)
            target = index + step
            if not 0 <= target < len(ids):
                return False
            ids[index], ids[target] = ids[target], ids[index]
            self.conn.executemany(
                "UPDATE project_parts SET sort_order=? WHERE id=?", enumerate(ids))
        return True

    def project_part_name_exists(self, name, exclude_id=None):
        """工程内是否已有同名零部件（忽略大小写与首尾空格）。

        返回匹配到的 id；不存在返回 None。重名拦截在 UI 与数据层双重生效。
        """
        text = str(name or "").strip()
        if not text:
            return None
        if exclude_id is None:
            row = self.conn.execute(
                "SELECT id FROM project_parts WHERE TRIM(name)=? COLLATE NOCASE "
                "LIMIT 1", (text,)).fetchone()
        else:
            row = self.conn.execute(
                "SELECT id FROM project_parts WHERE TRIM(name)=? COLLATE NOCASE "
                "AND id<>? LIMIT 1", (text, exclude_id)).fetchone()
        return row["id"] if row else None

    def create_project_part(self, name, cabinet_id=None, mounting="cabinet", device_id=None,
                            kind="device", link_cabinet_id=None, remark="", connector_id=None,
                            part_folder_id=None, quantity=None, pin_remarks=None, text_color="",
                            *, _defer_device_import=False, _defer_commit=False):
        name = str(name or "").strip()
        # 柜子引用柜子：被引用的柜子本身已有一条同名“柜本体”零部件，
        # 这里允许引用条目沿用柜名，不按普通零部件做重名拦截。
        if not (kind == "cabinet" and link_cabinet_id is not None):
            exists = self.project_part_name_exists(name)
            if exists is not None:
                raise ValueError(i18n.trf("工程中已存在同名元件标识“{name}”，请更换名称。",
                                          name=name))
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM project_parts WHERE cabinet_id IS ? AND mounting IS ?",
            (cabinet_id, mounting)).fetchone()["c"]
        from contextlib import nullcontext
        with nullcontext() if _defer_commit else self.conn:
            ref = dict(device_id=device_id, connector_id=connector_id,
                       pin_remarks=decode_point_remarks(pin_remarks))
            if not _defer_device_import:
                ref = self.project_device_reference(**ref)
            cur = self.conn.execute(
                "INSERT INTO project_parts(name, kind, device_id, cabinet_id, link_cabinet_id, "
                "mounting, remark, sort_order, connector_id, part_folder_id, quantity, pin_remarks, "
                "text_color) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (name, kind, ref["device_id"], cabinet_id, link_cabinet_id, mounting, remark, n,
                 ref["connector_id"], part_folder_id, quantity,
                 json.dumps(ref["pin_remarks"], ensure_ascii=False), text_color or ""))
        return cur.lastrowid

    def update_project_part(self, part_id, *, reference_changes=None, **fields):
        keys = [k for k in fields if k in ("name", "kind", "device_id", "cabinet_id",
                                           "link_cabinet_id", "mounting", "remark",
                                           "connector_id", "part_folder_id", "quantity", "pin_remarks",
                                           "text_color")]
        if not keys:
            if reference_changes:
                with self.conn:
                    self._apply_part_reference_changes(*reference_changes)
            return
        if "name" in fields:
            new_name = str(fields["name"] or "").strip()
            exists = self.project_part_name_exists(new_name, exclude_id=part_id)
            if exists is not None:
                raise ValueError(i18n.trf("工程中已存在同名元件标识“{name}”，请更换名称。",
                                          name=new_name))
            fields["name"] = new_name
        if "pin_remarks" in fields:
            fields["pin_remarks"] = decode_point_remarks(fields["pin_remarks"])
        if "text_color" in fields:
            fields["text_color"] = fields["text_color"] or ""
        sql = "UPDATE project_parts SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?"
        with self.conn:
            fields = self.project_device_reference(**fields)
            if "pin_remarks" in fields:
                fields["pin_remarks"] = json.dumps(fields["pin_remarks"], ensure_ascii=False)
            self.conn.execute(sql, [fields[k] for k in keys] + [part_id])
            if ("device_id" in keys and fields["device_id"] and not reference_changes
                    and "part_id" in self._columns("cabinet_layout_items")):
                changes = self._part_layout_changes(part_id, fields["device_id"], fields.get("quantity"))
                self._apply_part_reference_changes({"pages": [], "layout": changes}, "after")
            if reference_changes:
                self._apply_part_reference_changes(*reference_changes)

    @staticmethod
    def device_pin_references(old, new):
        """Match equivalent plugs and pins by their labels across library copies."""
        old_plugs = (old or {}).get("connectors") or []
        new_plugs = (new or {}).get("connectors") or []
        refs = {"devices": {}, "connectors": {}, "pins": {}, "attachments": {}}

        def match(row, candidates, key):
            value = key(row)
            found = [row for row in candidates if value and key(row) == value]
            return found[0] if len(found) == 1 else None

        def plug_pins(plug):
            return tuple(sorted(str(pin.get("number") or "") for pin in plug.get("pins") or ()))

        def pin_number(row):
            return str(row.get("number") or "")

        for plug in old_plugs:
            target = new_plugs[0] if len(old_plugs) == len(new_plugs) == 1 else None
            if target is None:
                for key in (lambda row: row.get("plug_no"), lambda row: row.get("model"), plug_pins):
                    if match(plug, old_plugs, key) is plug:
                        target = match(plug, new_plugs, key)
                    if target is not None:
                        break
            if target is None or target["id"] in refs["connectors"].values():
                continue
            refs["connectors"][plug["id"]] = target["id"]
            pins = plug.get("pins") or ()
            for pin in pins:
                if match(pin, pins, pin_number) is not pin:
                    continue
                dest = match(pin, target.get("pins") or (), pin_number)
                if dest is not None:
                    refs["pins"][pin["id"]] = dest["id"]
        if old and new:
            refs["devices"][old["id"]] = new["id"]
        return refs

    def replace_project_part_device(self, part_id, **fields):
        """Replace a part's device and detach its previous schematic connections."""
        part, old = self.get_part_context(part_id)
        changes = {"pages": [], "layout": []}
        with self.conn:
            fields = self.project_device_reference(refresh_definition=True, **fields)
            device_id = fields["device_id"]
            if device_id != part["device_id"]:
                new = self.expand_terminal_block(part, self.get_device_full(device_id))
                refs = self.device_pin_references(old, new)
                old_connector = part.get("connector_id")
                if old_connector is not None:
                    fields["connector_id"] = refs["connectors"].get(old_connector)
                self._replace_part_page_refs(part_id, refs, changes["pages"])
                changes["layout"] = self._part_layout_changes(part_id, device_id, fields.get("quantity"))
            else:
                stale = {old_id for old_id, current in self._called_device_revision_pairs()
                         if current == device_id}
                refs = self.device_pin_references(None, None)
                for old_id in sorted(stale):
                    previous = self.expand_terminal_block(part, self.get_device_full(old_id))
                    for field, mapping in self.device_pin_references(previous, old).items():
                        refs[field].update(mapping)
                if stale:
                    self._replace_part_page_refs(part_id, refs, changes["pages"], only_stale=True)
                connector = part.get("connector_id")
                if connector is not None:
                    fields["connector_id"] = refs["connectors"].get(connector, connector)
            self.update_project_part(part_id, reference_changes=(changes, "after"), **fields)
        if self._called_device_receipt(device_id):
            self._locked_called_devices.discard(device_id)
        return changes

    def _replace_part_page_refs(self, part_id, refs, changes, *, only_stale=False):
        def has_mapping(value, field):
            return str(value).lstrip("-").isdigit() and int(value) in refs[field]

        for page in self.list_pages():
            instances = [el for el in page["elements"] if el.get("part_id") == part_id]
            if not instances:
                continue
            replacements = {}
            for element in instances:
                if only_stale:
                    replacement = self._remap_snapshot_refs(element, refs)
                    if replacement != element:
                        replacements[element["uid"]] = replacement
                    continue
                replacement = dict(element)
                connector = element.get("connector_id")
                if connector is not None and not has_mapping(connector, "connectors"):
                    replacement.pop("connector_id", None)
                if not has_mapping(element.get("pin_id"), "pins"):
                    replacement.pop("pin_id", None)
                shown = element.get("pins_shown")
                encoded = isinstance(shown, str)
                if encoded:
                    try:
                        shown = json.loads(shown)
                    except ValueError:
                        shown = None
                pins = ([pin for pin in shown if has_mapping(pin, "pins")]
                        if isinstance(shown, (list, tuple)) else [])
                if pins:
                    replacement["pins_shown"] = json.dumps(pins) if encoded else pins
                else:
                    replacement.pop("pins_shown", None)
                replacements[element["uid"]] = self._remap_snapshot_refs(replacement, refs)

            if not replacements:
                continue
            points = {el["uid"] for el in instances if el["uid"] in replacements and single_pin_instance(el)}
            updates = wire_pin_removal_updates(page["wires"], replacements.keys(), points)
            wires = []
            for wire in page["wires"]:
                updated = updates.get(wire["uid"], wire)
                if updated is None:
                    continue
                detached = {end for end in ("a", "b")
                            if isinstance(wire.get(end), dict)
                            and wire[end].get("el") in replacements}
                if detached:
                    updated["pin_detached"] = sorted(detached | set(updated.get("pin_detached") or ()))
                wires.append(updated)
            elements = [replacements.get(el.get("uid"), el) for el in page["elements"]]
            before = {key: page[key] for key in ("elements", "wires")}
            after = {"elements": elements, "wires": wires}
            if before != after:
                changes.append({"page_id": page["id"], "before": before, "after": after})

    def _part_layout_changes(self, part_id, device_id, quantity=None):
        if "part_id" not in self._columns("cabinet_layout_items"):
            return []
        rows = self.conn.execute("SELECT * FROM cabinet_layout_items WHERE part_id=? AND device_id IS NOT ?",
                                 (part_id, device_id)).fetchall()
        if not rows:
            return []
        dev = self.get_device_full(device_id) if device_id else None
        dev = dev or {}
        w, h = float(dev.get("layout_w") or 0), float(dev.get("layout_h") or 0)
        terminal = dev.get("category") == "terminal"
        usable = min(w, h) > 0 and (terminal or self.device_attachment_id(device_id, "__cabinet_layout__")
                                     or self.device_attachment_id(device_id, "__stp_mesh__"))
        qty = max(1, int(quantity or self.get_project_part(part_id).get("quantity") or 1)) if terminal else 1
        result = []
        for row in rows:
            current = dict(row)
            replacement = dict(current, device_id=device_id, single_w=w, single_h=h, quantity=qty) if usable else None
            holes = []
            if not usable and "part_item_id" in self._columns("cabinet_holes"):
                holes = [dict(r) for r in self.conn.execute(
                    "SELECT id,part_item_id FROM cabinet_holes WHERE part_item_id=?", (row["id"],))]
            result.append(dict(id=row["id"], before=current, after=replacement, holes=holes))
        return result

    def _apply_part_reference_changes(self, changes, direction):
        for page in changes["pages"]:
            data = page[direction]
            self.conn.execute("UPDATE pages SET elements=?, wires=? WHERE id=?",
                              (json.dumps(data["elements"], ensure_ascii=False),
                               json.dumps(data["wires"], ensure_ascii=False), page["page_id"]))
        for item in changes["layout"]:
            row = item[direction]
            if row is None:
                self.conn.execute("DELETE FROM cabinet_layout_items WHERE id=?", (item["id"],))
            elif item["after"] is None:
                columns = ",".join(row)
                params = ",".join("?" for _ in row)
                self.conn.execute(f"INSERT INTO cabinet_layout_items({columns}) VALUES({params})", tuple(row.values()))
            else:
                self.conn.execute("UPDATE cabinet_layout_items SET device_id=?,single_w=?,single_h=?,quantity=? WHERE id=?",
                                  (row["device_id"], row["single_w"], row["single_h"], row["quantity"], item["id"]))
            for hole in item["holes"]:
                self.conn.execute("UPDATE cabinet_holes SET part_item_id=? WHERE id=?",
                                  (hole["part_item_id"] if row else 0, hole["id"]))

    def _purge_cabinet_part_refs(self, part_id=None):
        """清理指定元件的柜内放置与孔位关联，或清理旧工程里的孤立引用。"""
        layout_table = "cabinet_layout_items"
        hole_table = "cabinet_holes"
        layout_columns = self._columns(layout_table)
        hole_columns = self._columns(hole_table)
        parameters = (part_id,) if part_id is not None else ()

        def affected(table):
            if part_id is not None:
                return "part_id > 0 AND part_id=?"
            return ("part_id > 0 AND NOT EXISTS (SELECT 1 FROM project_parts p "
                    f"WHERE p.id={table}.part_id)")

        if "part_id" in hole_columns:
            fields = "part_id=0, part_item_id=0" if "part_item_id" in hole_columns else "part_id=0"
            self.conn.execute(f"UPDATE {hole_table} SET {fields} WHERE {affected(hole_table)}",
                              parameters)
        if "part_id" in layout_columns:
            condition = affected(layout_table)
            if "part_item_id" in hole_columns:
                self.conn.execute(
                    f"UPDATE {hole_table} SET part_item_id=0 WHERE part_item_id IN "
                    f"(SELECT id FROM {layout_table} WHERE {condition})", parameters)
            self.conn.execute(f"DELETE FROM {layout_table} WHERE {condition}", parameters)

    def delete_project_part(self, part_id):
        """删除零部件，并清理所有页面中引用它的元素与相关连线。"""
        with self.conn:
            for row in self.conn.execute("SELECT id, elements, wires FROM pages").fetchall():
                try:
                    elements = json.loads(row["elements"] or "[]")
                    wires = json.loads(row["wires"] or "[]")
                except (json.JSONDecodeError, TypeError):
                    continue
                affected = [e for e in elements if e.get("part_id") == part_id]
                gone = {e.get("uid") for e in affected}
                if not gone:
                    continue
                elements = [e for e in elements if e.get("part_id") != part_id]

                points = {e.get("uid") for e in affected if single_pin_instance(e)}
                updates = wire_pin_removal_updates(wires, gone, points)
                wires = [data for wire in wires
                         if (data := updates.get(wire["uid"], wire)) is not None]
                self.conn.execute("UPDATE pages SET elements=?, wires=? WHERE id=?",
                                  (json.dumps(elements, ensure_ascii=False),
                                   json.dumps(wires, ensure_ascii=False), row["id"]))
            self._purge_cabinet_part_refs(part_id)
            self.conn.execute("DELETE FROM project_parts WHERE id=?", (part_id,))

    def get_part_context(self, part_id):
        """返回 (part, device_full)，柜子引用共用被引用柜子的备注。

        端子排零部件（quantity 非空）不复制设备到项目设备库：这里按数量把
        设备库中的 1 片端子展开成 1..N 个虚拟端子序号（负 id，不会与真实库 id 冲突），
        因此设备库里端子型号的插头/引脚改动会实时反映到项目端子排。
        """
        part = self.get_project_part(part_id)
        if part is None:
            return None, None
        if part.get("kind") == "cabinet" and (cabinet_id := part.get("link_cabinet_id")):
            cabinet = self.get_cabinet(cabinet_id)
            if cabinet is not None:
                part["remark"] = cabinet.get("remark") or ""
            if part.get("cabinet_id") != cabinet_id:
                body = self.get_cabinet_body_part(cabinet_id)
                if body is not None:
                    part["pin_remarks"] = body["pin_remarks"]
                    part["text_color"] = body["text_color"]
                    part["device_id"] = body["device_id"]
        dev = self.get_device_full(part["device_id"]) if part.get("device_id") else None
        if dev is not None:
            dev = self.expand_terminal_block(part, dev)
        return part, dev

    def equivalent_connector_for_part(self, part_id, connector_id):
        """Resolve a saved plug reference from an older copy of the same device."""
        part, current = self.get_part_context(part_id)
        if not current:
            return None
        base = (-connector_id) // 1000 if connector_id < 0 else connector_id
        schema = "glib" if self._is_global(base) else "main"
        source = self.conn.execute(f"SELECT device_id FROM {schema}.connectors WHERE id=?",
                                   (base,)).fetchone()
        if source is None or source["device_id"] == current["id"]:
            return None
        previous = self.get_device_full(source["device_id"])
        if not previous or any(previous[key] != current[key]
                               for key in ("name", "category", "part_number")):
            return None
        previous = self.expand_terminal_block(part, previous)
        return self.device_pin_references(previous, current)["connectors"].get(connector_id)

    @staticmethod
    def terminal_connector_id(index, base_connector_id):
        """端子排第 index 片端子的虚拟插头 id（负数，确定性，可持久化到页面）。"""
        return -(int(base_connector_id) * 1000 + int(index))

    @staticmethod
    def terminal_connector_index(connector_id):
        """从虚拟插头 id 反推端子序号（1..N）；真实 id 返回 None。"""
        if connector_id is None or int(connector_id) >= 0:
            return None
        return (-int(connector_id)) % 1000

    def expand_terminal_block(self, part, dev):
        """把端子排零部件按 quantity 展开为虚拟端子序号列表；非端子排原样返回。"""
        qty = part.get("quantity") if part else None
        if qty is None or not dev or dev.get("category") != "terminal":
            return dev
        try:
            qty = max(1, int(qty))
        except (TypeError, ValueError):
            return dev
        base_conns = dev.get("connectors") or []
        if not base_conns:
            return dev
        multi = len(base_conns) > 1
        out = dict(dev)
        conns = []
        for i in range(1, qty + 1):
            for j, c in enumerate(base_conns, start=1):
                nc = dict(c)
                nc["id"] = self.terminal_connector_id(i, c["id"])
                # 端子序号命名：单片端子 → “3”；多层端子 → “3-2”（第 3 个端子·第 2 层），
                # 这样多层端子排在左侧/图纸上都能直接读出序号
                nc["model"] = f"{i}-{j}" if multi else str(i)
                # 端子排的“端子序号”同时写入 plug_no：图纸说明里的 {plug_no}/{term}
                # 都显示该片端子的真实序号（旧设备 plug_no 为空也不会出现空白）
                nc["plug_no"] = nc["model"]
                nc["pins"] = [dict(p) for p in c.get("pins", [])]
                conns.append(nc)
        out["connectors"] = conns
        return out

    def _migrate_project_parts(self):
        """旧工程：把页面元素里的 device_id 迁移为项目零部件引用。"""
        rows = self.conn.execute("SELECT id, elements FROM pages").fetchall()
        first = self.list_cabinets()[0]["id"] if self.list_cabinets() else None
        for row in rows:
            try:
                elements = json.loads(row["elements"] or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            changed = False
            for e in elements:
                if e.get("device_id") and not e.get("part_id"):
                    dev = self.get_device_full(e["device_id"])
                    if dev is None:
                        continue
                    mount = dev.get("mounting", "cabinet")
                    base_name = dev["name"]
                    part_name = base_name
                    suffix = 2
                    while self.project_part_name_exists(part_name):
                        part_name = f"{base_name} {suffix}"
                        suffix += 1
                    e["part_id"] = self.create_project_part(
                        part_name, first, mount, device_id=dev["id"], _defer_device_import=True)
                    changed = True
            if changed:
                self.conn.execute("UPDATE pages SET elements=? WHERE id=?",
                                  (json.dumps(elements, ensure_ascii=False), row["id"]))
        self.conn.commit()

    # ---------- 页面分界线（可多条，可归属不同柜子，可指定柜内方向） ----------
    def list_page_dividers(self, page_id):
        rows = self.conn.execute(
            "SELECT d.*, c.name AS cabinet_name FROM page_dividers d "
            "LEFT JOIN cabinets c ON d.cabinet_id = c.id "
            "WHERE d.page_id=? ORDER BY d.sort_order, d.id", (page_id,)).fetchall()
        return [dict(r) for r in rows]

    def _ensure_default_page_dividers(self, page_id=None):
        migration_key = "default_cabinet_page_dividers"
        if (self.get_project_mode() == "none"
                or page_id is None and self.get_setting(migration_key)):
            return
        cabinets = self.list_cabinets()
        if not cabinets:
            return
        folders = {folder["id"]: folder for folder in self.list_folders()}
        pages = self.conn.execute(
            "SELECT p.id, p.folder_id FROM pages p WHERE (? IS NULL OR p.id=?) "
            "AND NOT EXISTS (SELECT 1 FROM page_dividers d WHERE d.page_id=p.id)",
            (page_id, page_id)).fetchall()
        with self.conn:
            for page in pages:
                folder = folders.get(page["folder_id"])
                cabinet_id = None
                while folder is not None and folder["kind"] not in ("parts_doc", "part"):
                    cabinet_id = cabinet_id or folder.get("cabinet_id")
                    folder = folders.get(folder["parent_id"])
                if folder is None:
                    self.conn.execute("INSERT INTO page_dividers(page_id, cabinet_id) VALUES(?,?)",
                                      (page["id"], cabinet_id or cabinets[0]["id"]))
            if page_id is None:
                self.conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?, '1')",
                                  (migration_key,))

    def add_page_divider(self, page_id, cabinet_id=None, label="", y_pct=65.0,
                         inside_side="top", color=""):
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM page_dividers WHERE page_id=?", (page_id,)).fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO page_dividers(page_id, cabinet_id, label, y_pct, inside_side, "
            "color, sort_order) VALUES(?,?,?,?,?,?,?)",
            (page_id, cabinet_id, label, float(y_pct), inside_side, color, n))
        self.conn.commit()
        return cur.lastrowid

    def update_page_divider(self, divider_id, **fields):
        keys = [k for k in fields if k in ("cabinet_id", "label", "y_pct", "inside_side", "color")]
        if not keys:
            return
        sql = "UPDATE page_dividers SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?"
        self.conn.execute(sql, [fields[k] for k in keys] + [divider_id])
        self.conn.commit()

    def delete_page_divider(self, divider_id):
        self.conn.execute("DELETE FROM page_dividers WHERE id=?", (divider_id,))
        self.conn.commit()

    # ---------- 网络（连线分组，内部使用） ----------
    def list_nets(self):
        rows = self.conn.execute("SELECT * FROM nets ORDER BY sort_order, id").fetchall()
        return [dict(r) for r in rows]

    def get_net(self, net_id):
        row = self.conn.execute("SELECT * FROM nets WHERE id=?", (net_id,)).fetchone()
        return dict(row) if row else None

    def list_net_cross_refs(self, net_id, current_page_id):
        """找到 net_id 匹配且在其他页面的连线，返回 [{page_id, page_name, col_ref, row_ref}, ...]。

        暂时用 page_name 代替精确的行列引用；后续可扩展为 pin position 反算列号。
        """
        refs = []
        if net_id is None:
            return refs
        for row in self.conn.execute("SELECT id, name, wires FROM pages").fetchall():
            if row["id"] == current_page_id:
                continue
            try:
                wires = json.loads(row["wires"] or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(wires, list):
                continue
            for w in wires:
                if not isinstance(w, dict):
                    continue
                if w.get("net_id") == net_id:
                    refs.append({
                        "page_id": row["id"],
                        "page_name": row["name"],
                        "col_ref": row["name"],
                        "row_ref": row["name"],
                    })
                    break   # 同一页面只记录一次
        return refs

    def create_net(self, name="", page_id=None):
        if not name.strip():
            name = self.next_net_name()
        n = self.conn.execute("SELECT COUNT(*) c FROM nets").fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO nets(name, page_id, sort_order) VALUES(?,?,?)", (name, page_id, n))
        self.conn.commit()
        return cur.lastrowid

    def next_net_name(self):
        nums = []
        for r in self.conn.execute("SELECT name FROM nets"):
            name = r["name"] or ""
            if name.startswith("N") and name[1:].isdigit():
                nums.append(int(name[1:]))
        return f"N{max(nums, default=0) + 1}"

    def rename_net(self, net_id, name):
        self.conn.execute("UPDATE nets SET name=? WHERE id=?", (name, net_id))
        self.conn.commit()

    def delete_net(self, net_id):
        for row in self.conn.execute("SELECT id, wires FROM pages").fetchall():
            try:
                wires = json.loads(row["wires"] or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            kept = [w for w in wires if w.get("net_id") != net_id]
            if len(kept) != len(wires):
                self.conn.execute("UPDATE pages SET wires=? WHERE id=?",
                                  (json.dumps(kept, ensure_ascii=False), row["id"]))
        self.conn.execute("DELETE FROM nets WHERE id=?", (net_id,))
        self.conn.commit()

    # ---------- 设备库（纯设备，不分柜内柜外；通用库 + 项目库两层） ----------
    def list_devices(self, search="", scope=None, *, summary=False):
        """列出设备（通用库 + 项目库合并）；scope 可筛选 'global' / 'project'。"""
        kw = f"%{search.strip()}%"
        queries = []
        # UNION ALL 按列位置对齐，旧库通过 ALTER TABLE 补过字段，物理列顺序可能不同。
        columns = "id, name, part_number, category, subcategory"
        if not summary:
            columns += (", remark, symbol, symbol_variant, connector_symbols, "
                        "layout_w, layout_h, layout_d, layout_rot")
        if scope in (None, "global"):
            queries.append(
                f"SELECT {columns}, 'global' AS scope FROM glib.devices "
                "WHERE name LIKE :kw OR part_number LIKE :kw")
        if scope in (None, "project"):
            queries.append(
                f"SELECT {columns}, 'project' AS scope FROM main.devices "
                "WHERE name LIKE :kw OR part_number LIKE :kw")
        if not queries:
            return []
        sql = " UNION ALL ".join(queries) + " ORDER BY category, subcategory, name"
        superseded = self._superseded_called_device_ids() if scope != "global" else set()
        return [dict(r) for r in self.conn.execute(sql, {"kw": kw}) if r["id"] not in superseded]

    def get_device_full(self, device_id):
        p = "glib" if self._is_global(device_id) else "main"
        row = self.conn.execute(f"SELECT * FROM {p}.devices WHERE id=?",
                                (device_id,)).fetchone()
        if row is None:
            return None
        dev = dict(row)
        try:
            dev["symbol"] = json.loads(dev["symbol"]) if dev.get("symbol") else None
        except (json.JSONDecodeError, TypeError):
            dev["symbol"] = None
        dev["connectors"] = []
        for c in self.conn.execute(
                f"SELECT * FROM {p}.connectors WHERE device_id=? ORDER BY sort_order, id",
                (device_id,)):
            conn = dict(c)
            conn["pins"] = self.get_connector_pins(device_id, conn["id"])
            dev["connectors"].append(conn)
        dev["attachments"] = [dict(a) for a in self.conn.execute(
            f"SELECT id, filename FROM {p}.attachments WHERE device_id=?", (device_id,))]
        return dev

    def create_device(self, category, name, part_number="", remark="", symbol_variant="simple",
                      scope="project", layout_w=0, layout_h=0, layout_d=0,
                      layout_rot=0, subcategory="", *, initialize_pins=False):
        """新建设备；手动新建时可同时生成插头与引脚。"""
        p = "glib" if scope == "global" else "main"
        template = None
        if initialize_pins:
            from .device_templates import DEVICE_TEMPLATES
            variant = "terminal" if category == "terminal" else resolve_variant(category, symbol_variant)
            template = DEVICE_TEMPLATES[variant]
        with self.conn:
            if p == "glib":
                self._persist_global_category(category)
            device_id = self.conn.execute(
                f"INSERT INTO {p}.devices(category, subcategory, name, part_number, remark, "
                "symbol_variant, layout_w, layout_h, layout_d, layout_rot, symbol) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (category, subcategory, name, part_number, remark, symbol_variant,
                 layout_w, layout_h, layout_d, layout_rot, "")).lastrowid
            if template is not None:
                self._apply_device_template(p, device_id, template,
                                            name if category == "terminal" else "")
        return device_id

    def _apply_device_template(self, schema, device_id, template, terminal_name):
        """新建时复制符号和点位布局，并在同一事务中重绑定点位。"""
        refs = {"devices": {}, "connectors": {}, "pins": {}, "attachments": {}}
        connector_symbols = {}
        for index, connector in enumerate(template["connectors"]):
            connector_id = self.conn.execute(
                f"INSERT INTO {schema}.connectors(device_id, model, plug_no, sort_order) "
                "VALUES(?,?,?,?)",
                (device_id, terminal_name, terminal_name or connector["number"], index)).lastrowid
            refs["connectors"][connector["id"]] = connector_id
            for pin_index, (old_pin_id, number) in enumerate(connector["pins"]):
                refs["pins"][old_pin_id] = self.conn.execute(
                    f"INSERT INTO {schema}.pins(connector_id, number, sort_order) VALUES(?,?,?)",
                    (connector_id, number, pin_index)).lastrowid
            if connector["symbol"]:
                connector_symbols[connector_id] = connector["symbol"]
        for connector_id, symbol in connector_symbols.items():
            self.conn.execute(f"UPDATE {schema}.connectors SET symbol=? WHERE id=?",
                              (json.dumps(self._remap_snapshot_refs(symbol, refs), ensure_ascii=False),
                               connector_id))
        if template["symbol"]:
            symbol = self._remap_snapshot_refs(template["symbol"], refs)
            self.conn.execute(f"UPDATE {schema}.devices SET symbol=? WHERE id=?",
                              (json.dumps(symbol, ensure_ascii=False), device_id))

    def update_device(self, device_id, **fields):
        p = "glib" if self._is_global(device_id) else "main"
        keys = [k for k in fields if k in ("category", "subcategory", "name", "part_number",
                                           "remark", "symbol_variant", "layout_w", "layout_h",
                                           "layout_d", "layout_rot")]
        if not keys:
            return
        sql = f"UPDATE {p}.devices SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?"
        with self.conn:
            previous_name = None
            if "name" in keys:
                if p == "glib":
                    previous = self.conn.execute("SELECT name FROM glib.devices WHERE id=?",
                                                 (device_id,)).fetchone()
                    previous_name = previous["name"] if previous else None
                self._rename_fixed_terminal_connector(p, device_id, fields["name"])
            if p == "glib" and "category" in keys:
                self._persist_global_category(fields["category"])
            self.conn.execute(sql, [fields[k] for k in keys] + [device_id])
            if p == "glib" and "name" in keys:
                self._refresh_called_device_names(device_id, previous_name=previous_name)

    def _rename_fixed_terminal_connector(self, schema, device_id, name, *, global_id=None):
        previous_names = "SELECT d.name"
        args = (name, name, device_id, device_id)
        if schema == "glib":
            previous_names += (
                " UNION ALL SELECT original_name FROM glib.device_sync_conflicts "
                "WHERE device_id=d.id")
        elif global_id is not None:
            previous_names += " UNION ALL SELECT original_name FROM glib.device_sync_conflicts WHERE device_id=?"
            args += (global_id,)
        self.conn.execute(
            f"UPDATE {schema}.connectors SET model=?, plug_no=? WHERE device_id=? "
            f"AND EXISTS (SELECT 1 FROM {schema}.devices d WHERE d.id=? AND d.category='terminal' "
            f"AND {schema}.connectors.model={schema}.connectors.plug_no "
            f"AND {schema}.connectors.model IN ({previous_names})) "
            f"AND (SELECT COUNT(*) FROM {schema}.connectors WHERE device_id=?)=1",
            (*args, device_id))

    def _sync_called_symbols(self, global_id, symbols):
        """只同步本次保存的符号，保留工程元件、插头和接线引用的本地 ID。"""
        key = self.get_setting(self.CALLED_PROJECT_KEY)
        if not key:
            return
        targets = self.conn.execute(
            "SELECT s.device_id, s.revision FROM glib.project_device_sync s "
            "JOIN main.devices d ON d.id=s.device_id "
            "WHERE s.project_key=? AND s.global_id=? AND EXISTS "
            "(SELECT 1 FROM main.project_device_origins o WHERE o.device_id=s.device_id)",
            (key, global_id)).fetchall()
        if not targets:
            return
        source = self.get_device_full(global_id)
        for did, revision in targets:
            if self.called_device_is_read_only(did):
                continue
            rows = self._device_library_rows(did, "main")
            if self._called_revision(rows) != revision:
                continue
            local = self.get_device_full(did)
            refs = self.device_pin_references(source, local)
            # 同一安装的原始映射优先，插头改名、引脚重号时仍能准确定位。
            origin = self.conn.execute(
                "SELECT ids,identity FROM project_device_origins WHERE device_id=? AND global_id=?",
                (did, global_id)).fetchone()
            if origin and json.loads(origin["identity"])[:1] == [self._called_library_key()]:
                recorded = json.loads(origin["ids"])
                for table in ("connectors", "pins"):
                    valid = {r["id"] for r in rows[table]}
                    refs[table].update({int(k): v for k, v in recorded.get(table, {}).items() if v in valid})
            if any(cid is not None and cid not in refs["connectors"] for cid in symbols):
                continue
            if any(pin["id"] not in refs["pins"] for conn in source["connectors"]
                   if symbols.get(None) or symbols.get(conn["id"]) for pin in conn["pins"]):
                continue
            for connector_id, symbol in symbols.items():
                mapped = self._remap_snapshot_refs(symbol, refs)
                text = "" if mapped is None else json.dumps(mapped, ensure_ascii=False)
                if connector_id is not None:
                    self.conn.execute("UPDATE main.connectors SET symbol=? WHERE id=? AND device_id=?",
                                      (text, refs["connectors"][connector_id], did))
                else:
                    self.conn.execute("UPDATE main.devices SET symbol=? WHERE id=?", (text, did))
            self.conn.execute("UPDATE main.devices SET symbol_variant=? WHERE id=?",
                              (source["symbol_variant"], did))
            self._accept_called_device(did, global_id)

    def update_device_symbol(self, device_id, symbol):
        """symbol 为 dict；传 None 表示恢复自动布局。"""
        p = "glib" if self._is_global(device_id) else "main"
        text = "" if symbol is None else json.dumps(symbol, ensure_ascii=False)
        with self.conn:
            self.conn.execute(f"UPDATE {p}.devices SET symbol=? WHERE id=?", (text, device_id))
            if p == "glib":
                self._sync_called_symbols(device_id, {None: symbol})

    def delete_device(self, device_id):
        self.delete_devices([device_id])

    def check_devices_deletable(self, device_ids):
        used = self.used_project_device_ids().intersection(device_ids)
        if used:
            names = []
            for device_id in sorted(used):
                schema = "glib" if self._is_global(device_id) else "main"
                row = self.conn.execute(f"SELECT name FROM {schema}.devices WHERE id=?",
                                        (device_id,)).fetchone()
                names.append(row["name"] if row else str(device_id))
            raise ValueError(i18n.trf("零部件「{names}」已应用在当前项目，无法删除。",
                                      names="、".join(names)))
        if any(self.called_device_is_read_only(device_id) for device_id in device_ids):
            raise ValueError(i18n.tr("通用库调用零部件尚未同步，定义为只读"))

    def delete_devices(self, device_ids):
        ids = list(dict.fromkeys(device_ids))
        if not ids:
            return
        with self.conn:
            if not self.conn.in_transaction:
                self.conn.execute("BEGIN IMMEDIATE")
            self.check_devices_deletable(ids)
            for device_id in ids:
                self._delete_unused_device(device_id)

    def _delete_unused_device(self, device_id):
        p = "glib" if self._is_global(device_id) else "main"
        if p == "glib":
            rows = self._device_library_rows(device_id, p)
            if rows:
                dev = rows["devices"][0]
                self.conn.execute("INSERT OR REPLACE INTO glib.deleted_definitions VALUES(?,?,?)",
                                  (device_identity.definition(self, rows), dev["name"], dev["part_number"]))
                self.conn.execute("DELETE FROM glib.device_sync_conflicts WHERE device_id=?", (device_id,))
                self.conn.execute("DELETE FROM glib.project_device_sync WHERE global_id=?", (device_id,))
        for c in self.conn.execute(f"SELECT id FROM {p}.connectors WHERE device_id=?", (device_id,)):
            self._clear_cabinet_connector_refs(c["id"])
            self.conn.execute(f"DELETE FROM {p}.pins WHERE connector_id=?", (c["id"],))
        self.conn.execute(f"DELETE FROM {p}.connectors WHERE device_id=?", (device_id,))
        self.conn.execute(f"DELETE FROM {p}.attachments WHERE device_id=?", (device_id,))
        self.conn.execute(f"DELETE FROM {p}.devices WHERE id=?", (device_id,))

    def device_scope(self, device_id):
        """设备所属库：'global' 通用设备库 / 'project' 项目设备库。"""
        return "global" if self._is_global(device_id) else "project"

    def copy_device(self, device_id, name=None):
        full = self.get_device_full(device_id)
        if full is None:
            return None
        scope = self.device_scope(device_id)
        return self.copy_device_to_library(
            device_id, scope, name or self.unique_copy_name(full["name"], scope))

    def device_name_in_scope(self, name, scope, exclude_id=None):
        """目标库里是否已有同名设备（只看目标库，用于复制冲突判断）。"""
        name = (name or "").strip()
        if not name:
            return None
        p = "glib" if scope == "global" else "main"
        owned = (" AND NOT EXISTS (SELECT 1 FROM main.project_device_origins o "
                 "WHERE o.device_id=d.id)" if p == "main" else "")
        row = self.conn.execute(
            f"SELECT id, name FROM {p}.devices d WHERE name=? AND id<>?{owned} LIMIT 1",
            (name, exclude_id if exclude_id is not None else -1)).fetchone()
        return dict(row) if row else None

    def unique_copy_name(self, base, scope):
        """按目标库的已有名称生成可用副本名。"""
        base = (base or "").strip() or i18n.tr("未命名设备")

        def available(name):
            return self.device_name_in_scope(name, scope) is None

        if available(base):
            return base
        candidate = i18n.trf("{name}-副本", name=base)
        number = 2
        while not available(candidate):
            candidate = i18n.trf("{name}-副本{n}", name=base, n=number)
            number += 1
        return candidate

    def library_ready(self, scope):
        """目标库是否可写：通用库文件存在、可写且已建表；项目库始终可用。"""
        if scope != "global":
            return True
        try:
            self.conn.execute("SELECT 1 FROM glib.devices LIMIT 1").fetchone()
        except sqlite3.DatabaseError:
            return False
        path = global_library_path()
        return bool(path) and os.path.isfile(path) and os.access(path, os.W_OK)

    def _register_custom_category(self, key, label, scope):
        """确保目标库认识自定义类型；返回目标库里应写入的类型 key。"""
        key = str(key or "")
        label = str(label or "").strip()
        if not key or not label:
            return key
        if scope == "project":
            try:
                nk, _nl = self.add_custom_category(label)
                return nk
            except Exception:
                return key
        data = self._read_global_custom_categories()
        if key in data:
            return key
        for k, v in data.items():
            if v == label:
                return k
        data[key] = label
        try:
            self._write_global_custom_categories(data)
        except sqlite3.DatabaseError:
            pass
        return key

    def copy_device_to_library(self, device_id, target_scope, name=None, *, subcategory=None,
                               category=None):
        """把设备完整复制到指定设备库，返回新设备 id。

        复制内容：设备字段与符号、连接器（model/model_wire/plug_no/符号/图片）、
        引脚（number/name/description/definition）、附件、自定义类型映射。
        目标库同名会被拒绝（由调用方先用 unique_copy_name 生成可用名）。
        """
        full = self.get_device_full(device_id)
        if full is None:
            raise ValueError(i18n.tr("源设备不存在，可能已被删除。"))
        target = "global" if target_scope == "global" else "project"
        if not self.library_ready(target):
            raise ValueError(i18n.tr("目标设备库不可用（文件不存在或只读）。"))
        new_name = (name or full.get("name") or "").strip()
        if not new_name:
            raise ValueError(i18n.tr("设备名称为空，无法复制。"))
        if self.device_name_in_scope(new_name, target) is not None:
            raise ValueError(i18n.trf("目标库已存在同名设备“{name}”。", name=new_name))
        cat = str(full.get("category") or "other")
        variant = full.get("symbol_variant") or "auto"
        custom = dict(self._read_global_custom_categories())
        custom.update(self._read_custom_categories())
        if category is not None:
            variant = "terminal" if cat == "terminal" else resolve_variant(cat, variant)
            cat = category
        elif cat in custom and target != self.device_scope(device_id):
            cat = self._register_custom_category(cat, custom[cat], target)
        # 先读附件，读不到就不产生半成品
        attachments = []
        for a in full.get("attachments") or []:
            fn, blob = self.get_attachment(a["id"])
            if not fn:
                raise ValueError(i18n.trf("附件“{name}”读取失败，已取消复制。",
                                          name=a.get("filename") or "?"))
            attachments.append((a["id"], fn, blob or b""))
        try:
            new_id = self.create_device(cat, new_name, full.get("part_number") or "",
                                        full.get("remark") or "",
                                        variant,
                                        scope=target,
                                        layout_w=full.get("layout_w") or 0,
                                        layout_h=full.get("layout_h") or 0,
                                        layout_d=full.get("layout_d") or 0,
                                        layout_rot=full.get("layout_rot") or 0,
                                        subcategory=(full.get("subcategory") or "")
                                        if subcategory is None else subcategory)
        except sqlite3.OperationalError as exc:
            if "readonly" in str(exc).lower():
                raise ValueError(i18n.tr("目标设备库只读，无法写入。"))
            raise
        except sqlite3.DatabaseError as exc:
            raise ValueError(i18n.trf("目标设备库写入失败：{err}", err=str(exc)))
        try:
            refs = {"devices": {device_id: new_id}, "connectors": {}, "pins": {}, "attachments": {}}
            connector_symbols = {}
            fixed = has_fixed_terminal_connector(full)
            for conn in full.get("connectors") or []:
                cid = self.add_connector(
                    new_id, new_name if fixed else conn.get("model") or "",
                    conn.get("model_wire") or "", allow_extra=True,
                    plug_no=new_name if fixed else conn.get("plug_no", ""))
                refs["connectors"][conn["id"]] = cid
                sym = conn.get("symbol") or ""
                if sym:
                    try:
                        obj = json.loads(sym) if isinstance(sym, str) else sym
                        if isinstance(obj, dict):
                            connector_symbols[cid] = obj
                    except (json.JSONDecodeError, TypeError):
                        pass
                img = self.get_connector_image(conn["id"])
                if img:
                    self.set_connector_image(cid, img)
                for pin in conn.get("pins") or []:
                    refs["pins"][pin["id"]] = self.add_pin(
                        cid, pin.get("number") or "", pin.get("name") or "",
                        pin.get("description") or "", pin.get("definition") or "",
                        pin.get("remark") or "")
            for aid, fn, blob in attachments:
                refs["attachments"][aid] = self.add_attachment(new_id, self._remap_gallery_filename(fn, refs["connectors"]), blob)
            for cid, symbol in connector_symbols.items():
                self.set_connector_symbol(cid, self._remap_snapshot_refs(symbol, refs))
            if isinstance(full.get("symbol"), dict):
                self.update_device_symbol(new_id, self._remap_snapshot_refs(full["symbol"], refs))
            legacy = full.get("connector_symbols")
            if legacy:
                try:
                    decoded = json.loads(legacy)
                except (ValueError, TypeError):
                    decoded = None
                if isinstance(decoded, dict):
                    legacy = json.dumps(self._remap_snapshot_refs(
                        {"connector_symbols": decoded}, refs)["connector_symbols"], ensure_ascii=False)
                schema = "glib" if target == "global" else "main"
                with self.conn:
                    self.conn.execute(f"UPDATE {schema}.devices SET connector_symbols=? WHERE id=?",
                                      (legacy, new_id))
        except Exception:
            # 复制失败不留半成品
            self.delete_device(new_id)
            raise
        return new_id

    # ---------- 设备库导入 / 导出（.oclib 共享文件） ----------
    LIBRARY_FORMAT = "orange-circuit-device-library"

    def export_library(self, path, scopes=("global", "project"), device_ids=None, *, report=None, run_bg=None):
        """把设备库（默认通用库 + 当前项目库）导出为 .oclib（JSON）。

        包含设备符号、插头、引脚、插头说明图与附件图片，可直接分享或上传到
        设备库共享网页；导入端按 scope 写回对应库。
        device_ids 为 None 时导出整库；否则只导出指定的设备（通用库 id >= 1000000）。
        """
        payload = self.export_library_payload(scopes=scopes, device_ids=device_ids)

        def write():
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
            return len(payload["devices"])

        if report:
            report(65, "正在保存设备库…")
        return run_bg(write) if run_bg else write()

    def export_library_payload(self, scopes=("global", "project"), device_ids=None):
        """构造 .oclib 的 JSON 内容（不落盘）；device_ids=None 表示整库。"""
        wanted = None if device_ids is None else {int(x) for x in device_ids}
        categories = dict(self._read_global_custom_categories())
        categories.update(self._read_custom_categories())
        payload = {
            "format": self.LIBRARY_FORMAT,
            "version": 1,
            "app": "OrangeCircuit",
            "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            # 与软件分类树使用同一份映射：通用库 + 当前工程自定义类型。
            "categories": categories,
            "devices": [],
        }
        for scope in scopes:
            for row in self.list_devices("", scope=scope):
                if wanted is not None and int(row["id"]) not in wanted:
                    continue
                full = self.get_device_full(row["id"])
                if full is None:
                    continue
                conns = []
                for c in full.get("connectors", []):
                    img = self.get_connector_image(c["id"])
                    conns.append({
                        "model": c.get("model", ""),
                        "model_wire": c.get("model_wire", ""),
                        "plug_no": c.get("plug_no", ""),
                        "symbol": c.get("symbol") or "",
                        "image_b64": base64.b64encode(img).decode() if img else "",
                        "pins": [{
                            "number": p.get("number", ""),
                            "name": p.get("name", ""),
                            "description": p.get("description", ""),
                            "definition": p.get("definition", ""),
                            "remark": p.get("remark", ""),
                            "pin_id": p["id"],
                        } for p in c.get("pins", [])],
                        "connector_id": c["id"],
                    })
                atts = []
                for a in full.get("attachments", []):
                    fn, blob = self.get_attachment(a["id"])
                    if fn:
                        atts.append({"filename": fn,
                                     "data_b64": base64.b64encode(blob or b"").decode()})
                payload["devices"].append({
                    "scope": scope,
                    "category": full.get("category", "other"),
                    "subcategory": full.get("subcategory") or "",
                    "name": full.get("name", ""),
                    "part_number": full.get("part_number", ""),
                    "remark": full.get("remark", ""),
                    "symbol_variant": full.get("symbol_variant", "auto"),
                    "layout_w": full.get("layout_w") or 0,
                    "layout_h": full.get("layout_h") or 0,
                    "layout_d": full.get("layout_d") or 0,
                    "layout_rot": full.get("layout_rot") or 0,
                    "symbol": full.get("symbol"),
                    "connectors": conns,
                    "attachments": atts,
                })
        return payload

    def import_library(self, path, conflict="skip"):
        """导入设备库文件（.oclib JSON，或整库原样导出的 .ocdb SQLite）。

        conflict: skip=跳过同名 / overwrite=覆盖同名 / rename=自动改名后导入。
        scope 按文件里记录的值写回（通用库 / 当前项目库）。
        返回 {"added","replaced","skipped","failed"} 统计。
        """
        with open(path, "rb") as f:
            raw = f.read()
        if raw[:16] == SQLITE_MAGIC:
            payload = library_payload_from_sqlite(raw)
        else:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                payload = None
        if not isinstance(payload, dict) or payload.get("format") != self.LIBRARY_FORMAT:
            raise ValueError(i18n.tr("不是有效的设备库文件（.oclib / .ocdb）。"))
        # 自定义设备类型：按名称映射到当前工程已有的类型（没有则新建）
        global_keys = {item.get("category") for item in payload.get("devices") or []
                       if isinstance(item, dict) and item.get("scope") == "global"}
        cat_map = {}
        for key, label in (payload.get("categories") or {}).items():
            try:
                scope = "global" if key in global_keys else "project"
                nk, _nl = self.add_custom_category(label, scope=scope)
                cat_map[key] = nk
            except Exception:
                continue
        stats = {"added": 0, "replaced": 0, "skipped": 0, "failed": 0}
        used_ids = self.used_project_device_ids() if conflict == "overwrite" else set()
        for item in payload.get("devices") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                stats["failed"] += 1
                continue
            scope = "global" if item.get("scope") == "global" else "project"
            existed = self._device_by_name(name)
            if existed is not None:
                if conflict == "skip" or (conflict == "overwrite" and (
                        existed["id"] in used_ids or self.called_device_is_read_only(existed["id"]))):
                    stats["skipped"] += 1
                    continue
                if conflict == "overwrite":
                    self.delete_device(existed["id"])
                    stats["replaced"] += 1
                else:
                    name = self._unique_device_name(name)
            cat = cat_map.get(str(item.get("category") or "other"),
                              str(item.get("category") or "other"))
            try:
                did = self.create_device(
                    cat, name, str(item.get("part_number") or ""),
                    str(item.get("remark") or ""),
                    str(item.get("symbol_variant") or "auto"), scope=scope,
                    layout_w=float(item.get("layout_w") or 0),
                    layout_h=float(item.get("layout_h") or 0),
                    layout_d=float(item.get("layout_d") or 0),
                    layout_rot=float(item.get("layout_rot") or 0),
                    subcategory=str(item.get("subcategory") or ""))
                def read_symbol(value):
                    if isinstance(value, dict):
                        return value
                    try:
                        parsed = json.loads(value) if isinstance(value, str) else None
                    except (json.JSONDecodeError, TypeError):
                        return None
                    return parsed if isinstance(parsed, dict) else None

                refs = {"devices": {}, "connectors": {}, "pins": {}, "attachments": {}}
                connector_symbols = {}
                for c in item.get("connectors") or []:
                    if not isinstance(c, dict):
                        continue
                    cid = self.add_connector(
                        did, str(c.get("model") or ""),
                        str(c.get("model_wire") or ""), allow_extra=True,
                        plug_no=str(c.get("plug_no") or "") or None)
                    old_connector = str(c.get("connector_id") or "")
                    if old_connector.isdecimal():
                        refs["connectors"][int(old_connector)] = cid
                    symbol = read_symbol(c.get("symbol"))
                    if symbol is not None:
                        connector_symbols[cid] = symbol
                    if c.get("image_b64"):
                        try:
                            self.set_connector_image(
                                cid, base64.b64decode(c["image_b64"]))
                        except Exception:
                            pass
                    for p in c.get("pins") or []:
                        if not isinstance(p, dict):
                            continue
                        pin = self.add_pin(cid, str(p.get("number") or ""),
                                           str(p.get("name") or ""),
                                           str(p.get("description") or ""),
                                           str(p.get("definition") or ""),
                                           str(p.get("remark") or ""))
                        old_pin = str(p.get("pin_id") or "")
                        if old_pin.isdecimal():
                            refs["pins"][int(old_pin)] = pin
                for cid, symbol in connector_symbols.items():
                    self.set_connector_symbol(cid, self._remap_snapshot_refs(symbol, refs))
                symbol = read_symbol(item.get("symbol"))
                if symbol is not None:
                    self.update_device_symbol(did, self._remap_snapshot_refs(symbol, refs))
                for a in item.get("attachments") or []:
                    if not isinstance(a, dict) or not a.get("filename"):
                        continue
                    try:
                        blob = base64.b64decode(a.get("data_b64") or "")
                    except Exception:
                        blob = b""
                    self.add_attachment(did, self._remap_gallery_filename(
                        str(a["filename"]), refs["connectors"]), blob)
                stats["added"] += 1
            except Exception:
                stats["failed"] += 1
        return stats

    def _device_by_name(self, name):
        """跨两个库按名称查找设备（同名在任一个库都算已存在）。"""
        for p, scope in (("main", "project"), ("glib", "global")):
            row = self.conn.execute(
                f"SELECT id FROM {p}.devices WHERE name=? LIMIT 1", (name,)).fetchone()
            if row is not None:
                return {"id": row["id"], "scope": scope}
        return None

    def _unique_device_name(self, name, max_try=99):
        for i in range(1, max_try + 1):
            cand = f"{name} ({i})"
            if self._device_by_name(cand) is None:
                return cand
        return name

    # ---------- 端子排 ----------
    def create_terminal_device(self, name="新端子排", part_number="", scope="project",
                               subcategory=""):
        """设备库新建端子排：固定只有 1 个端子序号。

        端子序号里配置几个引脚就有几个点位（引脚名同时决定点位标号，
        例如引脚 A/B → 端子 1 的点位为 1A、1B）。多层端子请在引脚名里区分，
        不再单独设置“端子对数”。
        """
        return self.create_device("terminal", name or "新端子排", part_number,
                                  symbol_variant="auto", scope=scope,
                                  subcategory=subcategory, initialize_pins=True)

    def create_terminal_block(self, base_device_id, count, name="", cabinet_id=None,
                              mounting="cabinet", part_folder_id=None, remark="", pin_remarks=None,
                              text_color=""):
        """项目内新建端子排：直接引用设备库中的 1 片端子型号，并按数量展开 1..N。

        不在项目设备库中复制新设备（库只保存单个型号供调用）；端子数量保存在
        零部件上，之后可随时修改，插头/引脚始终跟随设备库型号实时变化。
        """
        full = self.get_device_full(base_device_id)
        if full is None:
            raise ValueError(i18n.tr("未找到该端子排型号"))
        if not (full.get("connectors") or []):
            raise ValueError(i18n.tr("该端子排型号还没有插头与点位，请先在设备库中定义。"))
        count = max(1, int(count))
        explicit = bool((name or "").strip())
        label = (name or "").strip() or full["name"]
        if not explicit:
            base = label
            suffix = 2
            while self.project_part_name_exists(label):
                label = f"{base} {suffix}"
                suffix += 1
        return self.create_project_part(label, cabinet_id=cabinet_id, mounting=mounting,
                                        device_id=base_device_id, kind="device",
                                        part_folder_id=part_folder_id, quantity=count,
                                        remark=remark, pin_remarks=pin_remarks, text_color=text_color)

    # ---------- 插头 ----------
    def add_connector(self, device_id, model="", model_wire="", allow_extra=False,
                      plug_no=None):
        p = "glib" if self._is_global(device_id) else "main"
        dev_row = self.conn.execute(
            f"SELECT category, symbol_variant FROM {p}.devices WHERE id=?",
            (device_id,)).fetchone()
        order = self.conn.execute(
            f"SELECT COUNT(*) AS count, COALESCE(MAX(sort_order), -1) + 1 AS next_order "
            f"FROM {p}.connectors WHERE device_id=?", (device_id,)).fetchone()
        n = order["count"]
        if not allow_extra and dev_row:
            cat = dev_row["category"] or ""
            if cat == "terminal" and n >= 1:
                raise ValueError(i18n.tr("端子排只能有 1 个端子序号；多层请在引脚名里区分"
                                         "（例如 A/B、上层/下层）。"))
            if resolve_variant(cat, dev_row["symbol_variant"] or "") == "simple" \
                    and n >= 1:
                raise ValueError(i18n.tr("单体符号只能有 1 个插头；如需多个请把符号变体改为"
                                         "分离符号或多页分布。"))
        if plug_no is None:
            plug_no = str(n + 1)   # 插头序号默认按创建顺序自动编号，之后可修改
        cur = self.conn.execute(
            f"INSERT INTO {p}.connectors(device_id, model, model_wire, plug_no, sort_order) "
            "VALUES(?,?,?,?,?)",
            (device_id, model, model_wire, plug_no, order["next_order"]))
        self.conn.commit()
        return cur.lastrowid

    def move_connector(self, device_id, connector_id, step):
        return bool(self._move_device_rows("connectors", "device_id", device_id, {connector_id}, step))

    def move_pins(self, connector_id, pin_ids, step):
        return self._move_device_rows("pins", "connector_id", connector_id, set(pin_ids), step)

    def _move_device_rows(self, table, parent_key, parent_id, selected, step):
        """在同一插头或设备中调整排序，保留每一行的 ID。"""
        if not selected or step not in (-1, 1):
            return False
        schema = "glib" if self._is_global(parent_id) else "main"
        with self.conn:
            positions = {row["id"]: row["sort_order"] for row in self.conn.execute(
                f"SELECT id, sort_order FROM {schema}.{table} WHERE {parent_key}=? ORDER BY sort_order, id",
                (parent_id,))}
            ids = list(positions)
            if not selected.issubset(ids) or ids[0 if step < 0 else -1] in selected:
                return False
            indexes = range(1, len(ids)) if step < 0 else range(len(ids) - 2, -1, -1)
            for index in indexes:
                if ids[index] in selected and ids[index + step] not in selected:
                    ids[index], ids[index + step] = ids[index + step], ids[index]
            self.conn.executemany(
                f"UPDATE {schema}.{table} SET sort_order=? WHERE id=?",
                ((index, row_id) for index, row_id in enumerate(ids) if positions[row_id] != index))
        return ids

    def update_connector(self, connector_id, model=None, model_wire=None, plug_no=None):
        self.update_connectors({connector_id: {"model": model, "model_wire": model_wire,
                                               "plug_no": plug_no}})

    def update_connectors(self, edits):
        """在同一次事务里保存插头表中修改的字段。"""
        with self.conn:
            for connector_id, fields in edits.items():
                keys = [key for key in ("model", "model_wire", "plug_no") if fields.get(key) is not None]
                if keys:
                    schema = "glib" if self._is_global(connector_id) else "main"
                    assignments = ", ".join(f"{key}=?" for key in keys)
                    self.conn.execute(f"UPDATE {schema}.connectors SET {assignments} WHERE id=?",
                                      [fields[key] for key in keys] + [connector_id])

    def get_connector_symbol(self, connector_id):
        """返回 connector 上挂载的专用 symbol dict（若有），否则返回 None。"""
        p = "glib" if self._is_global(connector_id) else "main"
        row = self.conn.execute(f"SELECT symbol FROM {p}.connectors WHERE id=?",
                                (connector_id,)).fetchone()
        if row is None:
            return None
        sym = row["symbol"] or ""
        if not sym:
            return None
        try:
            import json as _json
            obj = _json.loads(sym)
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None

    def set_connector_symbol(self, connector_id, symbol):
        """symbol 为 dict；传 None 表示清空。"""
        p = "glib" if self._is_global(connector_id) else "main"
        row = self.conn.execute(f"SELECT device_id FROM {p}.connectors WHERE id=?",
                                (connector_id,)).fetchone()
        if row:
            self.set_connector_symbols(row[0], {connector_id: symbol})

    def set_connector_symbols(self, device_id, symbols):
        """一次保存同一零部件的插头符号，避免每个插头重复读取整套附件。"""
        if not symbols:
            return
        p = "glib" if self._is_global(device_id) else "main"
        with self.conn:
            self.conn.executemany(
                f"UPDATE {p}.connectors SET symbol=? WHERE id=? AND device_id=?",
                (("" if sym is None else json.dumps(sym, ensure_ascii=False), cid, device_id)
                 for cid, sym in symbols.items()))
            if p == "glib":
                self._sync_called_symbols(device_id, symbols)

    def get_connector_image(self, connector_id):
        """返回插头说明图片的字节（PNG/JPG），无图返回 None。"""
        p = "glib" if self._is_global(connector_id) else "main"
        row = self.conn.execute(f"SELECT image FROM {p}.connectors WHERE id=?",
                                (connector_id,)).fetchone()
        if row is None:
            return None
        return bytes(row["image"]) if row["image"] else None

    def set_connector_image(self, connector_id, data):
        """保存插头说明图片字节；传 None 表示清除。"""
        p = "glib" if self._is_global(connector_id) else "main"
        self.conn.execute(f"UPDATE {p}.connectors SET image=? WHERE id=?",
                          (data, connector_id))
        self.conn.commit()

    def _clear_cabinet_connector_refs(self, connector_id, cabinet_id=None):
        where = " AND cabinet_id=?" if cabinet_id is not None else ""
        params = (-int(connector_id),) if cabinet_id is None else (-int(connector_id), cabinet_id)
        for table, sql in (
            ("cabinet_holes", "UPDATE cabinet_holes SET part_id=0 WHERE part_id=?"),
            ("cabinet_layout_items", "DELETE FROM cabinet_layout_items WHERE part_id=?"),
        ):
            if "part_id" in self._columns(table):
                self.conn.execute(sql + where, params)

    def delete_connector(self, connector_id):
        p = "glib" if self._is_global(connector_id) else "main"
        connector = self.conn.execute(
            f"SELECT device_id FROM {p}.connectors WHERE id=?", (connector_id,)).fetchone()
        if connector is None:
            return
        device_id = connector["device_id"]
        if self.called_device_is_read_only(device_id):
            raise ValueError(i18n.tr("通用库调用零部件尚未同步，定义为只读"))
        with self.conn:
            self._clear_cabinet_connector_refs(connector_id)
            self.conn.execute(f"DELETE FROM {p}.pins WHERE connector_id=?", (connector_id,))
            self.conn.execute(f"DELETE FROM {p}.connectors WHERE id=?", (connector_id,))
            self.conn.execute(
                f"DELETE FROM {p}.attachments WHERE device_id=? AND instr(filename,?)=1",
                (device_id, f"{self.GALLERY_CONNECTOR_PREFIX}{connector_id}__"))

    # ---------- 引脚 ----------
    def get_connector_pins(self, device_id, connector_id):
        schema = "glib" if self._is_global(device_id) else "main"
        return [dict(pin) for pin in self.conn.execute(
            f"SELECT * FROM {schema}.pins WHERE connector_id=? ORDER BY sort_order, id",
            (connector_id,))]

    def replace_pins(self, connector_id, rows, *, terminal=False):
        """整表替换，保留同针脚号（端子按排序位置）的记录 ID。"""
        schema = "glib" if self._is_global(connector_id) else "main"
        table = f"{schema}.pins"
        with self.conn:
            existing = {}
            for pin in self.conn.execute(
                    f"SELECT id, number, sort_order FROM {table} WHERE connector_id=? "
                    "ORDER BY sort_order, id", (connector_id,)):
                key = int(pin["sort_order"] or 0) if terminal else pin["number"].strip()
                existing.setdefault(key, []).append(pin["id"])

            for index, row in enumerate(rows):
                order = row["position"] if terminal else index
                key = order if terminal else row["number"]
                matched = existing.get(key)
                values = (row["number"], row["definition"], row["description"],
                          row.get("remark", ""), order)
                if matched:
                    self.conn.execute(
                        f"UPDATE {table} SET number=?, definition=?, description=?, remark=?, "
                        "sort_order=? WHERE id=?", (*values, matched.pop(0)))
                else:
                    self.conn.execute(
                        f"INSERT INTO {table}(number, definition, description, remark, sort_order, "
                        "connector_id) VALUES(?,?,?,?,?,?)", (*values, connector_id))
            self.conn.executemany(f"DELETE FROM {table} WHERE id=?",
                                  ((pid,) for ids in existing.values() for pid in ids))

    def add_pin(self, connector_id, number, name="", description="", definition="", remark=""):
        return self._append_pins(connector_id, [(number, name, description, definition, remark)])[0]

    def add_pins(self, connector_id, numbers):
        return self._append_pins(connector_id, ((number, "", "", "", "") for number in numbers))

    def _append_pins(self, connector_id, rows):
        schema = "glib" if self._is_global(connector_id) else "main"
        sql = (f"INSERT INTO {schema}.pins(connector_id, number, name, description, definition, "
               "remark, sort_order) VALUES(?,?,?,?,?,?,?)")
        with self.conn:
            start = self.conn.execute(
                f"SELECT COALESCE(MAX(sort_order), -1) + 1 FROM {schema}.pins WHERE connector_id=?",
                (connector_id,)).fetchone()[0]
            return [self.conn.execute(sql, (connector_id, *fields, order)).lastrowid
                    for order, fields in enumerate(rows, start)]

    def update_pin(self, pin_id, **fields):
        self.update_pins({pin_id: fields})

    def update_pins(self, edits):
        """在同一次事务内保存引脚表的编辑。"""
        with self.conn:
            for pin_id, fields in edits.items():
                schema = "glib" if self._is_global(pin_id) else "main"
                keys = [key for key in ("number", "name", "description", "definition", "remark")
                        if key in fields]
                if keys:
                    assignments = ", ".join(f"{key}=?" for key in keys)
                    self.conn.execute(f"UPDATE {schema}.pins SET {assignments} WHERE id=?",
                                      [fields[key] for key in keys] + [pin_id])

    def delete_pin(self, pin_id):
        p = "glib" if self._is_global(pin_id) else "main"
        self.conn.execute(f"DELETE FROM {p}.pins WHERE id=?", (pin_id,))
        self.conn.commit()

    # ---------- 附件 ----------
    def set_device_gallery_source(self, device_id, prefix, filename="", data=None):
        schema = "glib" if self._is_global(device_id) else "main"
        with self.conn:
            self.conn.execute(
                f"DELETE FROM {schema}.attachments WHERE device_id=? AND instr(filename,?)=1",
                (device_id, prefix))
            if data:
                self.conn.execute(
                    f"INSERT INTO {schema}.attachments(device_id,filename,data) VALUES(?,?,?)",
                    (device_id, prefix + filename, data))

    def _restore_missing_manual_layouts(self):
        """旧版清除后重新手绘，只补回已同步、仍在使用且缺图的项目副本。"""
        key = self.get_setting(self.CALLED_PROJECT_KEY)
        if not key:
            return
        candidates = self.conn.execute(
            "SELECT DISTINCT d.id, s.global_id FROM main.devices d "
            "JOIN main.project_device_origins o ON o.device_id=d.id "
            "JOIN glib.project_device_sync s ON s.device_id=d.id AND s.project_key=? "
            "JOIN glib.devices g ON g.id=s.global_id AND g.name=d.name AND g.part_number=d.part_number "
            "WHERE d.layout_w=0 AND d.layout_h=0 AND g.layout_w>0 AND g.layout_h>0 "
            "AND EXISTS (SELECT 1 FROM main.project_parts p WHERE p.device_id=d.id) "
            "AND EXISTS (SELECT 1 FROM glib.attachments a WHERE a.device_id=g.id "
            "AND instr(a.filename,'__cabinet_layout____manual__')=1)", (key,)).fetchall()
        prefixes = ("__cabinet_layout__", "__layout_geom__", "__stp_mesh__", self.GALLERY_LAYOUT_PREFIX)
        for did, source in candidates:
            local = self._device_library_rows(did, "main")
            if any(a["filename"].startswith(prefixes) for a in local["attachments"]):
                continue
            original = self._device_library_rows(source, "glib")
            original["attachments"] = [a for a in original["attachments"]
                                       if not a["filename"].startswith(prefixes)]
            for field in ("layout_w", "layout_h", "layout_d", "layout_rot"):
                original["devices"][0][field] = local["devices"][0][field]
            if device_identity.definition(self, local) == device_identity.definition(self, original):
                self.sync_device_layout(source, only_copy=did)

    def sync_device_layout(self, device_id, *, clear=False, dimensions_only=False, only_copy=None):
        """按来源关联更新当前工程的布局数据，不凭名称匹配独立项目设备。"""
        source = "glib" if self._is_global(device_id) else "main"
        targets = {device_id}
        if only_copy is not None:
            if self.called_device_library_target(only_copy) != device_id:
                return
            targets = {only_copy}
        elif source == "glib":
            targets.update(did for did in self.called_device_ids()
                           if not self.called_device_is_read_only(did)
                           and self.device_definition_edit_target(did) == device_id)
        prefixes = ("__cabinet_layout__", "__layout_geom__", "__stp_mesh__", self.GALLERY_LAYOUT_PREFIX)
        predicate = " OR ".join("instr(filename,?)=1" for _ in prefixes)
        with self.conn:
            row = self.conn.execute(
                f"SELECT layout_w,layout_h,layout_d,layout_rot FROM {source}.devices WHERE id=?",
                (device_id,)).fetchone()
            if row is None:
                return
            dims = (0, 0, 0, 0) if clear else tuple(row)
            has_items = "device_id" in self._columns("cabinet_layout_items")
            has_holes = "part_item_id" in self._columns("cabinet_holes")
            for did in targets:
                schema = source if did == device_id else "main"
                if clear or did != device_id:
                    self.conn.execute(
                        f"UPDATE {schema}.devices SET layout_w=?,layout_h=?,layout_d=?,layout_rot=? WHERE id=?",
                        (*dims, did))
                    if not dimensions_only or clear:
                        self.conn.execute(
                            f"DELETE FROM {schema}.attachments WHERE device_id=? AND ({predicate})",
                            (did, *prefixes))
                        if not clear:
                            self.conn.execute(
                                "INSERT INTO main.attachments(device_id,filename,data) "
                                f"SELECT ?,filename,data FROM glib.attachments WHERE device_id=? AND ({predicate})",
                                (did, device_id, *prefixes))
                if has_items and clear:
                    if has_holes:
                        self.conn.execute(
                            "UPDATE cabinet_holes SET part_item_id=0 WHERE part_item_id IN "
                            "(SELECT id FROM cabinet_layout_items WHERE device_id=? AND kind='device')", (did,))
                    self.conn.execute("DELETE FROM cabinet_layout_items WHERE device_id=? AND kind='device'", (did,))
                elif has_items:
                    self.conn.execute(
                        "UPDATE cabinet_layout_items SET single_w=?,single_h=? WHERE device_id=? AND kind='device'",
                        (*dims[:2], did))
                if did != device_id and self.called_device_library_target(did) == device_id:
                    self._accept_called_device(did, device_id)
        getattr(self, "_mesh_cache", {}).clear()

    def save_layout_model(self, device_id, size, attachments):
        """随布局放置事务写入模型，仅同步明确关联的通用库来源。"""
        if not device_id or self._is_global(device_id):
            raise ValueError("无法保存到项目设备库")
        self._write_layout_model(device_id, size, attachments)
        self.sync_layout_model(device_id, size, attachments)

    def layout_model_target(self, device_id):
        source = self.device_definition_edit_target(device_id)
        if (source != device_id and self._is_global(source)
                and not self.device_attachment_id(source, "__stp_mesh__")):
            return source
        return None

    def sync_layout_model(self, device_id, size=None, attachments=None):
        source = self.layout_model_target(device_id)
        if not source:
            return False
        if attachments is None:
            dev = self.get_device_full(device_id)
            size = tuple(dev[k] for k in ("layout_w", "layout_h", "layout_d"))
            mesh_id = self.device_attachment_id(device_id, "__stp_mesh__")
            if not mesh_id:
                return False
            attachments = [self.get_attachment(mesh_id)]
            for prefix in ("__cabinet_layout__", self.GALLERY_LAYOUT_PREFIX):
                aid = self.device_attachment_id(device_id, prefix)
                if aid:
                    attachments.append(self.get_attachment(aid))
        self._write_layout_model(source, size, attachments)
        if self.called_device_library_target(device_id) == source:
            self._accept_called_device(device_id, source)
        return True

    def _write_layout_model(self, did, size, attachments):
        schema = "glib" if self._is_global(did) else "main"
        self.conn.execute(
            f"UPDATE {schema}.devices SET layout_w=?,layout_h=?,layout_d=? WHERE id=?",
            (*size, did))
        for filename, data in attachments:
            if filename.startswith("__cabinet_layout__") and self.device_attachment_id(did, "__cabinet_layout__"):
                continue
            self.conn.execute(f"INSERT INTO {schema}.attachments(device_id, filename, data) VALUES(?,?,?)",
                              (did, filename, data))
        getattr(self, "_mesh_cache", {}).clear()

    def add_attachment(self, device_id, filename, blob):
        if filename.startswith("__stp_mesh__"):
            getattr(self, "_mesh_cache", {}).clear()
        p = "glib" if self._is_global(device_id) else "main"
        cur = self.conn.execute(
            f"INSERT INTO {p}.attachments(device_id, filename, data) VALUES(?,?,?)",
            (device_id, filename, blob))
        self.conn.commit()
        return cur.lastrowid

    def get_attachment(self, attachment_id):
        p = "glib" if self._is_global(attachment_id) else "main"
        row = self.conn.execute(
            f"SELECT filename, data FROM {p}.attachments WHERE id=?",
            (attachment_id,)).fetchone()
        if row is None:
            return None, None
        return row["filename"], row["data"]

    def rename_attachment(self, attachment_id, filename):
        p = "glib" if self._is_global(attachment_id) else "main"
        with self.conn:
            result = self.conn.execute(
                f"UPDATE {p}.attachments SET filename=? WHERE id=?", (filename, attachment_id))
        return result.rowcount > 0

    def delete_attachment(self, attachment_id):
        cache = getattr(self, "_mesh_cache", {})
        for key in list(cache):
            if key[0] == attachment_id:
                cache.pop(key)
        p = "glib" if self._is_global(attachment_id) else "main"
        self.conn.execute(f"DELETE FROM {p}.attachments WHERE id=?", (attachment_id,))
        self.conn.commit()

    def device_attachment_id(self, device_id, prefix):
        """按文件名前缀取设备附件 id（柜内布局图 / STP 网格等）。"""
        if not device_id:
            return None
        p = "glib" if self._is_global(device_id) else "main"
        row = self.conn.execute(
            f"SELECT id FROM {p}.attachments WHERE device_id=? AND filename LIKE ? "
            "ORDER BY id DESC LIMIT 1", (device_id, prefix + "%")).fetchone()
        return row["id"] if row else None

    def device_layout_depth(self, device_id):
        if not device_id:
            return 0.0
        p = "glib" if self._is_global(device_id) else "main"
        row = self.conn.execute(
            f"SELECT layout_d FROM {p}.devices WHERE id=?", (device_id,)).fetchone()
        return float(row["layout_d"] or 0) if row else 0.0

    # ---------- 图片素材库（起始页 / 图纸导航中导入的图形，随工程保存） ----------
    def add_image_asset(self, name, blob):
        cur = self.conn.execute(
            "INSERT INTO img_assets(name, data) VALUES(?,?)", (name, blob))
        self.conn.commit()
        return cur.lastrowid

    def list_image_assets(self, with_data=False):
        """图片素材列表；with_data=True 时同时返回图像数据（用于缩略图）。"""
        cols = "id, name, data" if with_data else "id, name"
        rows = self.conn.execute(
            f"SELECT {cols} FROM img_assets ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def get_image_asset(self, asset_id):
        row = self.conn.execute(
            "SELECT name, data FROM img_assets WHERE id=?", (asset_id,)).fetchone()
        if row is None:
            return None, None
        return row["name"], row["data"]

    def rename_image_asset(self, asset_id, name):
        self.conn.execute("UPDATE img_assets SET name=? WHERE id=?", (name, asset_id))
        self.conn.commit()

    def delete_image_asset(self, asset_id):
        self.conn.execute("DELETE FROM img_assets WHERE id=?", (asset_id,))
        self.conn.commit()

    def update_image_asset_data(self, asset_id, blob):
        """更新素材图片内容（配置页调节后保存），名称保持不变。"""
        self.conn.execute("UPDATE img_assets SET data=? WHERE id=?", (blob, asset_id))
        self.conn.commit()

    def delete_image_asset_cascade(self, asset_id):
        """删除素材，同时从所有图纸中清除引用该素材的图片元素。

        返回被清理的页面数量。
        """
        try:
            aid = int(asset_id)
        except (TypeError, ValueError):
            return 0
        changed = []
        rows = self.conn.execute("SELECT id, elements FROM pages").fetchall()
        for row in rows:
            try:
                elements = json.loads(row["elements"] or "[]")
            except Exception:
                continue
            kept = []
            for e in elements:
                if isinstance(e, dict) and e.get("type") == "image":
                    try:
                        if int(e.get("asset_id")) == aid:
                            continue
                    except (TypeError, ValueError):
                        pass
                kept.append(e)
            if len(kept) != len(elements):
                changed.append((row["id"], kept))
        for pid, elements in changed:
            self.conn.execute("UPDATE pages SET elements=? WHERE id=?",
                              (json.dumps(elements, ensure_ascii=False), pid))
        try:
            harness_state = json.loads(self.get_setting("harness_state", "{}"))
        except (TypeError, ValueError):
            harness_state = {}
        harnesses = harness_state.get("harnesses", []) if isinstance(harness_state, dict) else []
        harness_changed = False
        for drawing in harnesses if isinstance(harnesses, list) else ():
            graphics = drawing.get("graphics") if isinstance(drawing, dict) else None
            if not isinstance(graphics, list):
                continue
            remaining = [item for item in graphics
                         if not (isinstance(item, dict) and item.get("type") == "image"
                                 and str(item.get("asset_id")) == str(aid))]
            if len(remaining) != len(graphics):
                drawing["graphics"] = remaining
                harness_changed = True
        if harness_changed:
            self.conn.execute("UPDATE settings SET value=? WHERE key=?",
                              (json.dumps(harness_state, ensure_ascii=False), "harness_state"))
        self.conn.execute("DELETE FROM img_assets WHERE id=?", (aid,))
        self.conn.commit()
        return len(changed)

    # ---------- 图纸结构（柜子文件夹 / 零部件说明文件夹 / 页面） ----------
    def list_folders(self):
        rows = self.conn.execute("SELECT * FROM folders ORDER BY sort_order, id").fetchall()
        return [dict(r) for r in rows]

    def create_folder(self, name, parent_id=None, kind="page", cabinet_id=None, mounting=None):
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM folders WHERE parent_id IS ?", (parent_id,)).fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO folders(name, parent_id, kind, cabinet_id, mounting, sort_order) "
            "VALUES(?,?,?,?,?,?)", (name, parent_id, kind, cabinet_id, mounting, n))
        self.conn.commit()
        return cur.lastrowid

    def rename_folder(self, folder_id, name):
        self.conn.execute("UPDATE folders SET name=? WHERE id=?", (name, folder_id))
        self.conn.commit()

    def delete_folder(self, folder_id):
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM pages WHERE folder_id=?", (folder_id,)).fetchone()["c"]
        if n:
            raise ValueError(i18n.tr("文件夹内仍有页面，请先删除或移动页面"))
        c = self.conn.execute(
            "SELECT COUNT(*) c FROM folders WHERE parent_id=?", (folder_id,)).fetchone()["c"]
        if c:
            raise ValueError(i18n.tr("文件夹内仍有子文件夹"))
        self.conn.execute("DELETE FROM folders WHERE id=?", (folder_id,))
        self.conn.commit()

    # ---------- 零部件文件夹（柜内/柜外分类归组） ----------
    def list_part_folders(self, cabinet_id=None, mounting=None):
        """零部件文件夹（folders.kind='part'），按柜子 + 柜内/柜外区分。"""
        sql = "SELECT * FROM folders WHERE kind='part'"
        args = []
        if cabinet_id is not None:
            sql += " AND cabinet_id IS ?"
            args.append(cabinet_id)
        if mounting is not None:
            sql += " AND mounting IS ?"
            args.append(mounting)
        sql += " ORDER BY sort_order, id"
        folders = [dict(row) for row in self.conn.execute(sql, args)]
        by_id = {folder["id"]: folder for folder in folders}
        for folder in folders:
            names = [folder["name"]]
            visited = {folder["id"]}
            parent_id = folder["parent_id"]
            while parent_id in by_id and parent_id not in visited:
                parent = by_id[parent_id]
                names.append(parent["name"])
                visited.add(parent_id)
                parent_id = parent["parent_id"]
            folder["path"] = " / ".join(reversed(names))
        return folders

    def create_part_folder(self, name, cabinet_id=None, mounting=None, parent_id=None):
        if parent_id is not None:
            parent = self.conn.execute(
                "SELECT cabinet_id, mounting FROM folders WHERE id=? AND kind='part'",
                (parent_id,)).fetchone()
            if parent is None or (parent["cabinet_id"], parent["mounting"]) != (cabinet_id, mounting):
                raise ValueError(i18n.tr("父文件夹不在当前柜子或安装位置中。"))
        return self.create_folder(name, parent_id=parent_id, kind="part",
                                  cabinet_id=cabinet_id, mounting=mounting)

    def delete_part_folder(self, folder_id):
        """删除零部件文件夹：内部零部件移到“未分类”，子文件夹一并删除。"""
        ids, stack = [folder_id], [folder_id]
        while stack:
            cur = stack.pop()
            for r in self.conn.execute(
                    "SELECT id FROM folders WHERE parent_id=? AND kind='part'", (cur,)):
                ids.append(r["id"])
                stack.append(r["id"])
        q = ",".join("?" for _ in ids)
        self.conn.execute(
            f"UPDATE project_parts SET part_folder_id=NULL WHERE part_folder_id IN ({q})", ids)
        self.conn.execute(f"DELETE FROM folders WHERE id IN ({q})", ids)
        self.conn.commit()

    def list_pages_in(self, folder_id):
        rows = self.conn.execute(
            "SELECT id, name, sort_order FROM pages WHERE folder_id IS ? ORDER BY sort_order, id",
            (folder_id,)).fetchall()
        return [dict(r) for r in rows]

    def list_pages(self):
        """返回工程中所有页面（含 elements），用于跨页查找零部件。"""
        rows = self.conn.execute(
            "SELECT id, folder_id, name, elements, wires FROM pages ORDER BY id").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["elements"] = json.loads(d.get("elements") or "[]")
            d["wires"] = json.loads(d.get("wires") or "[]")
            out.append(d)
        return out

    def get_page(self, page_id):
        row = self.conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
        if row is None:
            return None
        page = dict(row)
        page["elements"] = json.loads(page["elements"] or "[]")
        page["wires"] = json.loads(page["wires"] or "[]")
        return page

    def create_page(self, folder_id, name):
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM pages WHERE folder_id IS ?", (folder_id,)).fetchone()["c"]
        # 新页默认沿用同文件夹上一页的图框内容；没有则沿用工程级旧内容
        prev = self.conn.execute(
            "SELECT frame FROM pages WHERE folder_id IS ? ORDER BY sort_order DESC, id DESC LIMIT 1",
            (folder_id,)).fetchone()
        frame_json = None
        if prev is not None:
            frame_json = str(prev["frame"] or "").strip()
            if frame_json in ("", "{}"):
                frame_json = None
        if frame_json is None:
            legacy = self.get_frame_settings()
            frame_json = json.dumps(
                {key: str(legacy.get(key) or "") for key in FRAME_CONTENT_KEYS},
                ensure_ascii=False)
        cur = self.conn.execute(
            "INSERT INTO pages(folder_id, name, sort_order, frame) VALUES(?,?,?,?)",
            (folder_id, name, n, frame_json))
        self.conn.commit()
        self._ensure_default_page_dividers(cur.lastrowid)
        return cur.lastrowid

    def rename_page(self, page_id, name):
        self.conn.execute("UPDATE pages SET name=? WHERE id=?", (name, page_id))
        self.conn.commit()

    def delete_page(self, page_id):
        self.conn.execute("DELETE FROM pages WHERE id=?", (page_id,))
        self.conn.commit()

    def set_page_elements(self, page_id, elements):
        self.conn.execute("UPDATE pages SET elements=? WHERE id=?",
                          (json.dumps(elements, ensure_ascii=False), page_id))
        self.conn.commit()

    def set_page_wires(self, page_id, wires):
        self.set_pages_wires({page_id: wires})

    def set_pages_wires(self, updates):
        with self.conn:
            self.conn.executemany("UPDATE pages SET wires=? WHERE id=?",
                                  ((json.dumps(wires, ensure_ascii=False), page_id)
                                   for page_id, wires in updates.items()))

    # ---------- 图纸存档 / 读档（正式版图纸，只读查看） ----------
    ARCHIVE_LIMIT = 999

    def archive_status(self, page_id):
        row = self.conn.execute(
            "SELECT last_archive_version, (SELECT COUNT(*) FROM page_archives WHERE page_id=pages.id) "
            "FROM pages WHERE id=?", (page_id,)).fetchone()
        if row is None:
            raise ValueError("图纸已不存在。")
        return row[0], row[1]

    @staticmethod
    def checked_archive_version(version, previous):
        value = re.sub(r"^[Vv]", "", str(version).strip())
        if len(value) > 64 or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", value):
            raise ValueError("请输入数字版本号，例如 1、1.2 或 V1.10。")

        def key(text):
            parts = [int(n) for n in text.split(".")]
            while parts and not parts[-1]:
                parts.pop()
            return parts

        if previous and key(value) < key(previous):
            raise ValueError(f"版本号不能低于已发布的 V{previous}。")
        return value

    def create_page_archive(self, page_id, version, *, name=None):
        """把当前图纸存档为正式版（原样快照 elements/wires），返回存档 id。"""
        import datetime
        with self.conn:
            if not self.conn.in_transaction:
                self.conn.execute("BEGIN IMMEDIATE")
            previous, count = self.archive_status(page_id)
            if count >= self.ARCHIVE_LIMIT:
                raise ValueError("此图纸已保存 999 个正式版，请先删除旧版。")
            version = self.checked_archive_version(version, previous)
            stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            row = self.conn.execute("SELECT name FROM pages WHERE id=?", (page_id,)).fetchone()
            base = (name or row["name"] or "").strip() or "未命名图纸"
            cur = self.conn.execute(
                "INSERT INTO page_archives(page_id, name, elements, wires, created_at, version) "
                "SELECT id, ?, elements, wires, ?, ? FROM pages WHERE id=?",
                (f"{base}（正式版 V{version} · {stamp}）", stamp, version, page_id))
            self.conn.execute("UPDATE pages SET last_archive_version=? WHERE id=?", (version, page_id))
            return cur.lastrowid

    def list_page_archives(self, page_id=None):
        """列出存档（新→旧）；page_id=None 时列出全部图纸的存档。"""
        if page_id is None:
            rows = self.conn.execute(
                "SELECT id, page_id, name, created_at, version FROM page_archives "
                "ORDER BY id DESC").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id, page_id, name, created_at, version FROM page_archives "
                "WHERE page_id=? ORDER BY id DESC", (page_id,)).fetchall()
        return [dict(r) for r in rows]

    def get_page_archive(self, archive_id):
        """读取某个存档的完整内容（elements/wires 已解析）。"""
        row = self.conn.execute(
            "SELECT * FROM page_archives WHERE id=?", (archive_id,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["elements"] = json.loads(out.get("elements") or "[]")
        out["wires"] = json.loads(out.get("wires") or "[]")
        return out

    def delete_page_archive(self, archive_id):
        self.delete_page_archives([archive_id])

    def delete_page_archives(self, archive_ids):
        with self.conn:
            self.conn.executemany("DELETE FROM page_archives WHERE id=?", [(i,) for i in archive_ids])


    def set_wire_net(self, page_id, wire_uid, new_net_id):
        """把 pages.wires 中 uid=wire_uid 的那根线 net_id 改成 new_net_id。"""
        row = self.conn.execute(
            "SELECT wires FROM pages WHERE id=?", (page_id,)).fetchone()
        if row is None:
            return False
        try:
            wires = json.loads(row["wires"] or "[]")
        except (json.JSONDecodeError, TypeError):
            return False
        if not isinstance(wires, list):
            return False
        changed = False
        for w in wires:
            if isinstance(w, dict) and w.get("uid") == wire_uid:
                w["net_id"] = new_net_id
                changed = True
        if changed:
            self.conn.execute("UPDATE pages SET wires=? WHERE id=?",
                              (json.dumps(wires, ensure_ascii=False), page_id))
            self.conn.commit()
        return changed

    def list_all_wires(self):
        """返回全工程的连线列表
        [{page_id, page_name, wire_uid, net_id, a_el, a_pin, b_el, b_pin,
          cross_ref, label, points}]（points 用于跨页几何连通性判断）。"""
        rows = self.conn.execute(
            "SELECT p.id AS page_id, p.name AS page_name, p.wires "
            "FROM pages p").fetchall()
        result = []
        for row in rows:
            try:
                wires = json.loads(row["wires"] or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            if not isinstance(wires, list):
                continue
            for w in wires:
                if not isinstance(w, dict):
                    continue
                a = w.get("a") or {}
                b = w.get("b") or {}
                a_pin = a.get("pin", "") if isinstance(a, dict) else ""
                b_pin = b.get("pin", "") if isinstance(b, dict) else ""
                a_el = a.get("el", "") if isinstance(a, dict) else ""
                b_el = b.get("el", "") if isinstance(b, dict) else ""
                label = f"[{row['page_name']}] {a_el}.{a_pin} → {b_el}.{b_pin}"
                result.append({
                    "page_id": row["page_id"],
                    "page_name": row["page_name"],
                    "wire_uid": w.get("uid"),
                    "net_id": w.get("net_id"),
                    "a_el": a_el, "a_pin": a_pin,
                    "b_el": b_el, "b_pin": b_pin,
                    "cross_ref": w.get("cross_ref"),
                    "label": label,
                    # points 优先；引脚到引脚的导线没有手工折点，用保存的真实几何 _geom
                    "points": w.get("points") or w.get("_geom") or [],
                })
        return result

    def list_all_pages(self):
        """返回全部页面 [{id, name, folder_name, folder_kind}]。"""
        rows = self.conn.execute(
            "SELECT p.id, p.name, f.name AS folder_name, f.kind AS folder_kind "
            "FROM pages p "
            "LEFT JOIN folders f ON p.folder_id = f.id ORDER BY f.sort_order, p.sort_order, p.id"
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------- 示例数据 ----------
    def seed_sample_devices(self, scope="project"):
        """灌入示例设备；scope='global' 灌入通用设备库，'project' 灌入当前工程。"""
        mk = lambda *args: self.create_device(*args, scope=scope)  # noqa: E731
        # 示例数据允许多插头（用户界面仍按符号变体限制新增）
        addc = lambda d, m: self.add_connector(d, m, allow_extra=True)  # noqa: E731
        d1 = mk("relay", "中间继电器", "MY2NJ 220VAC", "欧姆龙 2 组转换触点")
        c = addc(d1, "MY2-14P 底座")
        for num, name, desc in [("13", "A1", "线圈正"), ("14", "A2", "线圈负"),
                                ("9", "COM1", "第 1 组公共"), ("1", "NO1", "第 1 组常开"),
                                ("4", "COM2", "第 2 组公共"), ("12", "NO2", "第 2 组常开")]:
            self.add_pin(c, num, name, desc)
        d2 = mk("controller", "PLC 控制器", "6ES7 214-1AG40", "S7-1200 DC/DC/DC")
        c = addc(d2, "X1 输入端子")
        for num, name, desc in [("L+", "24V+", "电源正"), ("M", "0V", "电源负"),
                                ("1", "DI0", "输入 0.0"), ("2", "DI1", "输入 0.1"),
                                ("3", "DI2", "输入 0.2"), ("4", "DI3", "输入 0.3")]:
            self.add_pin(c, num, name, desc)
        c = addc(d2, "X2 输出端子")
        for num, name, desc in [("M", "0V", "输出公共"), (".0", "DQ0", "输出 1.0"),
                                (".1", "DQ1", "输出 1.1"), (".2", "DQ2", "输出 1.2")]:
            self.add_pin(c, num, name, desc)
        d3 = mk("sensor", "接近开关", "E2E-X10ME1", "欧姆龙 M18 电感式")
        c = addc(d3, "M12 4芯插头")
        for num, name, desc in [("1", "BN", "棕色 24V+"), ("2", "WH", "白色 信号"),
                                ("3", "BK", "黑色 0V"), ("4", "BU", "蓝色 备用")]:
            self.add_pin(c, num, name, desc)
        d4 = mk("switch", "平头按钮", "LA38-11BN", "常开 1NO")
        c = addc(d4, "常开触点")
        self.add_pin(c, "1", "NO1", "")
        self.add_pin(c, "2", "NO2", "")
        d5 = mk("breaker", "微型断路器", "iC65N 3P D16", "")
        c = addc(d5, "上端子")
        for num, name, desc in [("1", "L1", "进线 A 相"), ("3", "L2", "进线 B 相"), ("5", "L3", "进线 C 相")]:
            self.add_pin(c, num, name, desc)
        c = addc(d5, "下端子")
        for num, name, desc in [("2", "U1", "出线 A 相"), ("4", "V1", "出线 B 相"), ("6", "W1", "出线 C 相")]:
            self.add_pin(c, num, name, desc)
        d6 = mk("power", "开关电源", "SDR-120-24", "导轨安装 120W")
        c = addc(d6, "输入端")
        for num, name, desc in [("L", "L", "火线"), ("N", "N", "零线"), ("PE", "PE", "地线")]:
            self.add_pin(c, num, name, desc)
        c = addc(d6, "输出端")
        self.add_pin(c, "V+", "24V+", "")
        self.add_pin(c, "V-", "0V", "")

        # 接触器（AC-3 18A 3P + 1NO+1NC 辅助触点）
        d7 = mk("contactor", "交流接触器", "CJX2-1810 220VAC", "18A 3P 常开辅助 1NO")
        c = addc(d7, "主回路 3P")
        for num, name, desc in [("1", "L1", "A 相进"), ("2", "U1", "A 相出"),
                                ("3", "L2", "B 相进"), ("4", "V1", "B 相出"),
                                ("5", "L3", "C 相进"), ("6", "W1", "C 相出")]:
            self.add_pin(c, num, name, desc)
        c = addc(d7, "线圈与辅助")
        for num, name, desc in [("A1", "A1", "线圈正"), ("A2", "A2", "线圈负"),
                                ("13", "NO13", "常开辅助进"), ("14", "NO14", "常开辅助出")]:
            self.add_pin(c, num, name, desc)

        # 热继电器（配 3P 接触器使用）
        d8 = mk("breaker", "热过载继电器", "JRS1-25/F 1.6-2.5A", "配 CJX2-18 配套")
        c = addc(d8, "主回路 3P")
        for num, name, desc in [("1", "L1", "进 A"), ("2", "T1", "出 A"),
                                ("3", "L2", "进 B"), ("4", "T2", "出 B"),
                                ("5", "L3", "进 C"), ("6", "T3", "出 C")]:
            self.add_pin(c, num, name, desc)
        c = addc(d8, "触点")
        for num, name, desc in [("95", "NC95", "常闭 95"), ("96", "NC96", "常闭 96"),
                                ("97", "NO97", "常开 97"), ("98", "NO98", "常开 98")]:
            self.add_pin(c, num, name, desc)

        # 指示灯（12/24VDC）
        d9 = mk("switch", "指示灯（绿）", "XD37-22D/G 24VDC", "圆形 22mm 绿色")
        c = addc(d9, "引脚")
        self.add_pin(c, "1", "K", "阴极 -")
        self.add_pin(c, "2", "A", "阳极 +")
        d10 = mk("switch", "指示灯（红）", "XD37-22D/R 24VDC", "圆形 22mm 红色")
        c = addc(d10, "引脚")
        self.add_pin(c, "1", "K", "阴极 -")
        self.add_pin(c, "2", "A", "阳极 +")

        # 双层接线端子：1 个端子序号，上层 A/B、下层 C/D（引脚名决定点位标号）
        d11 = mk("terminal", "双层接线端子 10 位", "UK 10N", "导轨安装 2.5mm²")
        c = addc(d11, "端子")
        for num, name, desc in [("A", "上层 A", "上层第 1 位"),
                                ("B", "上层 B", "上层第 2 位"),
                                ("C", "下层 A", "下层第 1 位"),
                                ("D", "下层 B", "下层第 2 位")]:
            self.add_pin(c, num, name, desc)

        # PLC 数字量扩展模块（8DI × 8DO）
        d12 = mk("controller", "PLC 扩展模块", "6ES7 223-1BH30", "S7-1200 8DI 8DO")
        c = addc(d12, "输入")
        for num in ("1", "3", "5", "7", "9", "11", "13", "15"):
            self.add_pin(c, num, f"DI{num}", f"数字输入 {num}")
        c = addc(d12, "输出")
        for num in ("2", "4", "6", "8", "10", "12", "14", "16"):
            self.add_pin(c, num, f"DO{num}", f"数字输出 {num}")
        c = addc(d12, "电源")
        self.add_pin(c, "L+", "L+", "24V+")
        self.add_pin(c, "M", "M", "0V")

        # 急停按钮
        d13 = mk("switch", "急停按钮（旋转复位）", "XB2-BS542", "红色蘑菇头 NC 1 闭")
        c = addc(d13, "常闭触点")
        self.add_pin(c, "1", "NC1", "常闭进")
        self.add_pin(c, "2", "NC2", "常闭出")

        # 柜体示例设备：新建柜子时从零件库调用（端子/插头定义在柜体设备本身上）
        d14 = mk("cabinet", "标准柜体", "AK-2000", "2000×800×600 落地柜")
        c = addc(d14, "柜内输出端子")
        for num in ("1", "2", "3", "4"):
            self.add_pin(c, num, f"X{num}", f"柜内端子 {num}")

        return [d1, d2, d3, d4, d5, d6, d7, d8, d9, d10, d11, d12, d13, d14]
