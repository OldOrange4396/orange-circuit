"""数据层：工程文件(.ocdb)为 SQLite 单文件。

层次：设备库(纯设备) → 柜子(顶层组织，亦为可复用零部件) → 项目零部件(柜内/柜外) → 页面元素
"""
import base64
import json
import os
import sqlite3
import time

from . import i18n

# 导线默认属性（直接嵌在 pages.wires JSON 里，无需 ALTER TABLE）
WIRE_DEFAULTS = {
    "color": "#212121",
    "line_width": 1.6,
    "line_type": "solid",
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
    name TEXT NOT NULL,
    part_number TEXT NOT NULL DEFAULT '',
    remark TEXT NOT NULL DEFAULT '',
    symbol TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT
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
    quantity INTEGER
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
    sort_order INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS page_dividers(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id INTEGER NOT NULL,
    cabinet_id INTEGER,
    label TEXT NOT NULL DEFAULT '',
    y_pct REAL NOT NULL DEFAULT 50,
    inside_side TEXT NOT NULL DEFAULT 'bottom',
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
"""

# 特殊零部件类别：引脚点位可单独一个一个拖到图纸（不整体拖插头）
PIN_LEVEL_CATEGORIES = {"controller", "cabinet", "terminal"}

# 默认引脚模板（端子排新建时写入：一个小方块 + 基准引脚 + {pin} 说明）
DEFAULT_PIN_TEMPLATE = {
    "w": 44, "h": 36,
    "shapes": [{"type": "rect", "x": -22, "y": -18, "w": 44, "h": 36,
                "stroke": "#212121", "fill": ""}],
    "pins": [{"pin_id": "BASE", "x": 0, "y": -18, "label": "1"}],
    "labels": [{"text": "{pin}", "x": 7, "y": -3, "size": 7.5, "stroke": "#37474f"}],
}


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
CATEGORY_NAMES = dict(CATEGORIES)
# 元件符号变体：决定 DeviceItem 默认布局与绘制策略
SYMBOL_VARIANTS = [
    ("simple", "单体符号（传感器、开关等，一个符号多点位）"),
    ("split", "分离符号（继电器：线圈 A1/A2 + 触点 13/14 分开画）"),
    ("terminal", "端子排（1 个端子序号 + 多个引脚；多层用引脚名区分）"),
    ("multipage", "多页分布（控制器/电控柜点位多页排布）"),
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
    "tb_w": 470, "tb_h": 92,
    "project": "项目名称", "drawing_no": "OC-0000",
    "designer": "", "checker": "", "date": "", "cols": 8, "rows": 6,
    "divider_pct": 45, "show_divider": False,
}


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


def global_library_path():
    """通用设备库文件路径（与程序同目录）。"""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "通用设备库.ocdb")


class Database:
    """打开 path=None 时为内存库（新建未保存的工程）。"""

    def __init__(self, path=None):
        self.path = path
        self.conn = sqlite3.connect(path or ":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._ensure_columns()
        self._load_custom_categories()
        self._attach_global()
        self._migrate_cabinets()
        self._migrate_project_parts()
        # 注：零部件必须归属真实柜子记录；旧工程遗留的无归属零部件在此归档
        self.migrate_orphan_parts()

    # ---------- 设备类型（含用户自定义） ----------
    CUSTOM_CATEGORY_KEY = "categories/custom"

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

    def _load_custom_categories(self):
        """把工程里保存的自定义类型补进模块级 CATEGORIES/CATEGORY_NAMES。"""
        for key, label in self._read_custom_categories().items():
            if not key or not label:
                continue
            if key not in dict(CATEGORIES):
                CATEGORIES.append((key, label))
            CATEGORY_NAMES[key] = label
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

    def add_custom_category(self, label):
        """新建自定义设备类型；同名类型直接复用。返回 (key, label)。"""
        label = (label or "").strip()
        if not label:
            raise ValueError(i18n.tr("设备类型名称不能为空。"))
        self._load_custom_categories()
        for key, lbl in CATEGORIES:
            if lbl == label:
                return key, lbl
        key = "custom_%d" % int(__import__("time").time() * 1000)
        data = self._read_custom_categories()
        data[key] = label
        self.conn.execute("INSERT OR REPLACE INTO settings(key, value) VALUES(?,?)",
                          (self.CUSTOM_CATEGORY_KEY,
                           json.dumps(data, ensure_ascii=False)))
        self.conn.commit()
        CATEGORIES.append((key, label))
        CATEGORY_NAMES[key] = label
        TAG_PREFIX.setdefault(key, "P")
        return key, label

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
            name TEXT NOT NULL,
            part_number TEXT NOT NULL DEFAULT '',
            remark TEXT NOT NULL DEFAULT '',
            symbol TEXT NOT NULL DEFAULT '',
            symbol_variant TEXT NOT NULL DEFAULT 'auto',
            connector_symbols TEXT NOT NULL DEFAULT '{}'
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
            sort_order INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS glib.attachments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            data BLOB NOT NULL
        );
        """)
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
        # 全局库自增 id 从 _GLOBAL_BASE 起步，避免与项目库 id 冲突
        for tbl in _GLOBAL_SEQ_TABLES:
            self.conn.execute(
                "INSERT OR IGNORE INTO glib.sqlite_sequence(name, seq) VALUES(?, ?)",
                (tbl, _GLOBAL_BASE - 1))
        self.conn.commit()
        if first:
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
            "devices": [("symbol", "TEXT NOT NULL DEFAULT ''"),
                        ("symbol_variant", "TEXT NOT NULL DEFAULT 'auto'"),
                        ("connector_symbols", "TEXT NOT NULL DEFAULT '{}'")],
            "pages": [("wires", "TEXT NOT NULL DEFAULT '[]'")],
            "folders": [("parent_id", "INTEGER"), ("kind", "TEXT NOT NULL DEFAULT 'page'"),
                        ("cabinet_id", "INTEGER"), ("mounting", "TEXT")],
            "cabinets": [("code", "TEXT NOT NULL DEFAULT ''"),
                         ("attrs", "TEXT NOT NULL DEFAULT ''"),
                         ("symbol", "TEXT NOT NULL DEFAULT ''"),
                         ("folder_id", "INTEGER"), ("doc_folder_id", "INTEGER")],
            "project_parts": [("link_cabinet_id", "INTEGER"),
                              ("connector_id", "INTEGER"),
                              ("part_folder_id", "INTEGER"),
                              ("quantity", "INTEGER")],
            "connectors": [("symbol", "TEXT NOT NULL DEFAULT ''"),
                           ("image", "BLOB"),
                           ("model_wire", "TEXT NOT NULL DEFAULT ''"),
                           ("plug_no", "TEXT NOT NULL DEFAULT ''")],
            "page_dividers": [("inside_side", "TEXT NOT NULL DEFAULT 'bottom'")],
            "pins": [("definition", "TEXT NOT NULL DEFAULT ''")],
        }
        for table, cols in specs.items():
            have = self._columns(table)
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
        if rows:
            try:
                cfg.update(json.loads(rows[0]["value"]))
            except (json.JSONDecodeError, TypeError):
                pass
        return cfg

    def save_frame_settings(self, cfg):
        merged = dict(FRAME_DEFAULTS)
        merged.update(cfg)
        self.conn.execute("INSERT INTO settings(key, value) VALUES('frame', ?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                          (json.dumps(merged, ensure_ascii=False),))
        self.conn.commit()

    # ---------- 工程 ----------
    def save_as(self, path):
        target = sqlite3.connect(path)
        self.conn.backup(target)
        target.commit()
        target.close()
        self.conn.close()
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.path = path
        self._attach_global()   # 重连后重新挂载通用设备库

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

    def create_cabinet(self, name, code="", remark="", attrs="", symbol="", device_id=None):
        """新建柜子：自动创建图纸文件夹（含"零部件说明"子文件夹与默认页面）。

        device_id：设备库中 category='cabinet' 的柜体设备（从设备库调用现有柜子，
        柜子的重载/多针插头等接口都定义在该设备上，与普通零部件的插头机制一致）。
        名称不可重复：重复时返回 None，由界面提示。
        """
        if self.cabinet_name_exists(name):
            return None
        n = self.conn.execute("SELECT COUNT(*) c FROM cabinets").fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO cabinets(name, code, remark, attrs, symbol, sort_order) VALUES(?,?,?,?,?,?)",
            (name, code, remark, attrs, symbol, n))
        cabinet_id = cur.lastrowid
        self.conn.commit()
        self._ensure_cabinet_assets(cabinet_id)
        self._ensure_cabinet_device(cabinet_id, device_id=device_id)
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
                if (refs <= 1 and not self._is_global(did)
                        and dev.get("name") != cab["name"]):
                    self.update_device(did, name=cab["name"])
                return did
        # 旧工程兼容：设备库已有同名柜体设备时自动关联；否则留空，
        # 由用户在柜子属性里从零件库选择柜子（不再凭空生成设备库内容）。
        for dev in self.list_devices(""):
            if dev.get("category") == "cabinet" and dev.get("name") == cab["name"]:
                self.conn.execute(
                    "UPDATE project_parts SET device_id=? WHERE id=?",
                    (dev["id"], part_row["id"]))
                self.conn.commit()
                return dev["id"]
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
                                     kind="cabinet", link_cabinet_id=cabinet_id)

    def update_cabinet(self, cabinet_id, name=None, code=None, remark=None, attrs=None,
                       symbol=None, device_id=None):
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
        if device_id is not None:
            self.conn.execute(
                "UPDATE project_parts SET device_id=? WHERE kind='cabinet' "
                "AND cabinet_id=? AND link_cabinet_id=?",
                (device_id, cabinet_id, cabinet_id))
            self.conn.commit()
        self._ensure_cabinet_assets(cabinet_id)
        self._ensure_cabinet_device(cabinet_id)
        if name is not None:
            self.conn.execute(
                "UPDATE project_parts SET name=? WHERE kind='cabinet' AND cabinet_id=? "
                "AND link_cabinet_id=?", (name, cabinet_id, cabinet_id))
            # 仅同步本柜独占的柜体设备名，避免误改多个柜子共享的设备库型号
            self.conn.execute(
                "UPDATE devices SET name=? WHERE category='cabinet' AND name!=? AND id IN ("
                "SELECT device_id FROM project_parts WHERE kind='cabinet' "
                "AND cabinet_id=? AND link_cabinet_id=?) AND id IN ("
                "SELECT device_id FROM project_parts WHERE kind='cabinet' "
                "GROUP BY device_id HAVING COUNT(*)=1)",
                (name, name, cabinet_id, cabinet_id))
            self.conn.commit()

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

    def get_cabinet_body_device_id(self, cabinet_id):
        """柜本体在设备库中关联的柜体设备 id（柜子引用零部件据此展示点位）。"""
        row = self.conn.execute(
            "SELECT device_id FROM project_parts WHERE kind='cabinet' "
            "AND cabinet_id=? AND link_cabinet_id=? LIMIT 1",
            (cabinet_id, cabinet_id)).fetchone()
        return row["device_id"] if row else None

    # ---------- 项目零部件（按柜子 + 柜内/柜外组织） ----------
    def list_project_parts(self, cabinet_id=None, mounting=None, search=""):
        """返回项目零部件（含设备型号/类别、所属柜子名、引用的柜子名，若指定了 connector 也带插头型号）。"""
        sql = ("SELECT p.*, d.part_number AS part_number, d.category AS category, "
               "d.name AS device_name, c.name AS cabinet_name, lc.name AS link_cabinet_name, "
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

    def create_project_part(self, name, cabinet_id=None, mounting="cabinet", device_id=None,
                            kind="device", link_cabinet_id=None, remark="", connector_id=None,
                            part_folder_id=None, quantity=None):
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM project_parts WHERE cabinet_id IS ? AND mounting IS ?",
            (cabinet_id, mounting)).fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO project_parts(name, kind, device_id, cabinet_id, link_cabinet_id, "
            "mounting, remark, sort_order, connector_id, part_folder_id, quantity) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (name, kind, device_id, cabinet_id, link_cabinet_id, mounting, remark, n,
             connector_id, part_folder_id, quantity))
        self.conn.commit()
        return cur.lastrowid

    def update_project_part(self, part_id, **fields):
        keys = [k for k in fields if k in ("name", "kind", "device_id", "cabinet_id",
                                           "link_cabinet_id", "mounting", "remark",
                                           "connector_id", "part_folder_id", "quantity")]
        if not keys:
            return
        sql = "UPDATE project_parts SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?"
        self.conn.execute(sql, [fields[k] for k in keys] + [part_id])
        self.conn.commit()

    def delete_project_part(self, part_id):
        """删除零部件，并清理所有页面中引用它的元素与相关连线。"""
        for row in self.conn.execute("SELECT id, elements, wires FROM pages").fetchall():
            try:
                elements = json.loads(row["elements"] or "[]")
                wires = json.loads(row["wires"] or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            gone = {e.get("uid") for e in elements if e.get("part_id") == part_id}
            if not gone:
                continue
            elements = [e for e in elements if e.get("part_id") != part_id]

            def _el(w):
                ref = w.get("a") if isinstance(w.get("a"), dict) else {}
                ref2 = w.get("b") if isinstance(w.get("b"), dict) else {}
                return ref.get("el"), ref2.get("el")

            wires = [w for w in wires
                     if not (set(_el(w)) & gone)]
            self.conn.execute("UPDATE pages SET elements=?, wires=? WHERE id=?",
                              (json.dumps(elements, ensure_ascii=False),
                               json.dumps(wires, ensure_ascii=False), row["id"]))
        self.conn.execute("DELETE FROM project_parts WHERE id=?", (part_id,))
        self.conn.commit()

    def get_part_context(self, part_id):
        """返回 (part, device_full)。柜子类零部件 device 为 None。

        端子排零部件（quantity 非空）不复制设备到项目设备库：这里按数量把
        设备库中的 1 片端子展开成 1..N 个虚拟端子序号（负 id，不会与真实库 id 冲突），
        因此设备库里端子型号的插头/引脚改动会实时反映到项目端子排。
        """
        part = self.get_project_part(part_id)
        if part is None:
            return None, None
        dev = self.get_device_full(part["device_id"]) if part.get("device_id") else None
        if dev is not None:
            dev = self.expand_terminal_block(part, dev)
        return part, dev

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
                    e["part_id"] = self.create_project_part(
                        dev["name"], first, mount, device_id=dev["id"])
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

    def add_page_divider(self, page_id, cabinet_id=None, label="", y_pct=50.0,
                         inside_side="bottom"):
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM page_dividers WHERE page_id=?", (page_id,)).fetchone()["c"]
        cur = self.conn.execute(
            "INSERT INTO page_dividers(page_id, cabinet_id, label, y_pct, inside_side, "
            "sort_order) VALUES(?,?,?,?,?,?)",
            (page_id, cabinet_id, label, float(y_pct), inside_side, n))
        self.conn.commit()
        return cur.lastrowid

    def update_page_divider(self, divider_id, **fields):
        keys = [k for k in fields if k in ("cabinet_id", "label", "y_pct", "inside_side")]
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
    def list_devices(self, search="", scope=None):
        """列出设备（通用库 + 项目库合并）；scope 可筛选 'global' / 'project'。"""
        kw = f"%{search.strip()}%"
        queries = []
        if scope in (None, "global"):
            queries.append(
                "SELECT *, 'global' AS scope FROM glib.devices "
                "WHERE name LIKE :kw OR part_number LIKE :kw")
        if scope in (None, "project"):
            queries.append(
                "SELECT *, 'project' AS scope FROM main.devices "
                "WHERE name LIKE :kw OR part_number LIKE :kw")
        if not queries:
            return []
        sql = " UNION ALL ".join(queries) + " ORDER BY category, name"
        return [dict(r) for r in self.conn.execute(sql, {"kw": kw})]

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
            conn["pins"] = [dict(p2) for p2 in self.conn.execute(
                f"SELECT * FROM {p}.pins WHERE connector_id=? ORDER BY sort_order, id",
                (conn["id"],))]
            dev["connectors"].append(conn)
        dev["attachments"] = [dict(a) for a in self.conn.execute(
            f"SELECT id, filename FROM {p}.attachments WHERE device_id=?", (device_id,))]
        return dev

    def create_device(self, category, name, part_number="", remark="", symbol_variant="simple",
                      scope="project"):
        """新建设备；scope='global' 存入通用设备库（跨项目共享）。"""
        p = "glib" if scope == "global" else "main"
        cur = self.conn.execute(
            f"INSERT INTO {p}.devices(category, name, part_number, remark, symbol_variant) "
            "VALUES(?,?,?,?,?)",
            (category, name, part_number, remark, symbol_variant))
        self.conn.commit()
        return cur.lastrowid

    def update_device(self, device_id, **fields):
        p = "glib" if self._is_global(device_id) else "main"
        keys = [k for k in fields if k in ("category", "name", "part_number", "remark", "symbol_variant")]
        if not keys:
            return
        sql = f"UPDATE {p}.devices SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?"
        self.conn.execute(sql, [fields[k] for k in keys] + [device_id])
        self.conn.commit()

    def update_device_symbol(self, device_id, symbol):
        """symbol 为 dict；传 None 表示恢复自动布局。"""
        p = "glib" if self._is_global(device_id) else "main"
        text = "" if symbol is None else json.dumps(symbol, ensure_ascii=False)
        self.conn.execute(f"UPDATE {p}.devices SET symbol=? WHERE id=?", (text, device_id))
        self.conn.commit()

    def delete_device(self, device_id):
        p = "glib" if self._is_global(device_id) else "main"
        for c in self.conn.execute(f"SELECT id FROM {p}.connectors WHERE device_id=?", (device_id,)):
            self.conn.execute(f"DELETE FROM {p}.pins WHERE connector_id=?", (c["id"],))
        self.conn.execute(f"DELETE FROM {p}.connectors WHERE device_id=?", (device_id,))
        self.conn.execute(f"DELETE FROM {p}.attachments WHERE device_id=?", (device_id,))
        self.conn.execute(f"DELETE FROM {p}.devices WHERE id=?", (device_id,))
        self.conn.commit()

    def device_scope(self, device_id):
        """设备所属库：'global' 通用设备库 / 'project' 项目设备库。"""
        return "global" if self._is_global(device_id) else "project"

    def other_library_device(self, name, scope, exclude_id=None):
        """跨库同名检测：在另一个设备库中查找同名设备。

        通用设备库与项目设备库等效，同名会导致选型时无法区分，必须修改一个。
        """
        name = (name or "").strip()
        if not name:
            return None
        p = "main" if scope == "global" else "glib"
        row = self.conn.execute(
            f"SELECT id, name FROM {p}.devices WHERE name=? AND id<>? LIMIT 1",
            (name, exclude_id if exclude_id is not None else -1)).fetchone()
        return dict(row) if row else None

    def copy_device(self, device_id):
        full = self.get_device_full(device_id)
        if full is None:
            return None
        scope = "global" if self._is_global(device_id) else "project"
        new_id = self.create_device(full["category"], full["name"] + " 副本",
                                    full["part_number"], full["remark"],
                                    full.get("symbol_variant", "auto"), scope=scope)
        for conn in full["connectors"]:
            cid = self.add_connector(new_id, conn["model"], allow_extra=True)
            for p in conn["pins"]:
                self.add_pin(cid, p["number"], p["name"], p["description"],
                             p.get("definition", ""))
        for a in full["attachments"]:
            fn, blob = self.get_attachment(a["id"])
            self.add_attachment(new_id, fn, blob)
        return new_id

    # ---------- 设备库导入 / 导出（.oclib 共享文件） ----------
    LIBRARY_FORMAT = "orange-circuit-device-library"

    def export_library(self, path, scopes=("global", "project"), device_ids=None):
        """把设备库（默认通用库 + 当前项目库）导出为 .oclib（JSON）。

        包含设备符号、插头、引脚、插头说明图与附件图片，可直接分享或上传到
        设备库共享网页；导入端按 scope 写回对应库。
        device_ids 为 None 时导出整库；否则只导出指定的设备（通用库 id >= 1000000）。
        """
        payload = self.export_library_payload(scopes=scopes, device_ids=device_ids)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        return len(payload["devices"])

    def export_library_payload(self, scopes=("global", "project"), device_ids=None):
        """构造 .oclib 的 JSON 内容（不落盘）；device_ids=None 表示整库。"""
        wanted = None if device_ids is None else {int(x) for x in device_ids}
        payload = {
            "format": self.LIBRARY_FORMAT,
            "version": 1,
            "app": "OrangeCircuit",
            "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "categories": self._read_custom_categories(),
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
                    "name": full.get("name", ""),
                    "part_number": full.get("part_number", ""),
                    "remark": full.get("remark", ""),
                    "symbol_variant": full.get("symbol_variant", "auto"),
                    "symbol": full.get("symbol"),
                    "connectors": conns,
                    "attachments": atts,
                })
        return payload

    def import_library(self, path, conflict="skip"):
        """导入 .oclib 设备库文件。

        conflict: skip=跳过同名 / overwrite=覆盖同名 / rename=自动改名后导入。
        scope 按文件里记录的值写回（通用库 / 当前项目库）。
        返回 {"added","replaced","skipped","failed"} 统计。
        """
        with open(path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        if not isinstance(payload, dict) or payload.get("format") != self.LIBRARY_FORMAT:
            raise ValueError(i18n.tr("不是有效的设备库文件（.oclib）。"))
        # 自定义设备类型：按名称映射到当前工程已有的类型（没有则新建）
        cat_map = {}
        for key, label in (payload.get("categories") or {}).items():
            try:
                nk, _nl = self.add_custom_category(label)
                cat_map[key] = nk
            except Exception:
                continue
        stats = {"added": 0, "replaced": 0, "skipped": 0, "failed": 0}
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
                if conflict == "skip":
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
                    str(item.get("symbol_variant") or "auto"), scope=scope)
                sym = item.get("symbol")
                if isinstance(sym, dict):
                    self.update_device_symbol(did, sym)
                elif isinstance(sym, str) and sym.strip():
                    try:
                        self.update_device_symbol(did, json.loads(sym))
                    except (json.JSONDecodeError, TypeError):
                        pass
                for c in item.get("connectors") or []:
                    if not isinstance(c, dict):
                        continue
                    cid = self.add_connector(
                        did, str(c.get("model") or ""),
                        str(c.get("model_wire") or ""), allow_extra=True,
                        plug_no=str(c.get("plug_no") or "") or None)
                    raw = c.get("symbol")
                    if isinstance(raw, dict):
                        self.set_connector_symbol(cid, raw)
                    elif isinstance(raw, str) and raw.strip():
                        try:
                            self.set_connector_symbol(cid, json.loads(raw))
                        except (json.JSONDecodeError, TypeError):
                            pass
                    if c.get("image_b64"):
                        try:
                            self.set_connector_image(
                                cid, base64.b64decode(c["image_b64"]))
                        except Exception:
                            pass
                    for p in c.get("pins") or []:
                        if not isinstance(p, dict):
                            continue
                        self.add_pin(cid, str(p.get("number") or ""),
                                     str(p.get("name") or ""),
                                     str(p.get("description") or ""),
                                     str(p.get("definition") or ""))
                for a in item.get("attachments") or []:
                    if not isinstance(a, dict) or not a.get("filename"):
                        continue
                    try:
                        blob = base64.b64decode(a.get("data_b64") or "")
                    except Exception:
                        blob = b""
                    self.add_attachment(did, str(a["filename"]), blob)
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
    def create_terminal_device(self, name="新端子排", part_number="", scope="project"):
        """设备库新建端子排：固定只有 1 个端子序号。

        端子序号里配置几个引脚就有几个点位（引脚名同时决定点位标号，
        例如引脚 A/B → 端子 1 的点位为 1A、1B）。多层端子请在引脚名里区分，
        不再单独设置“端子对数”。
        """
        dev_id = self.create_device("terminal", name or "新端子排", part_number,
                                    symbol_variant="auto", scope=scope)
        cid = self.add_connector(dev_id, "端子")
        for label in ("A", "B"):
            self.add_pin(cid, label)
        self.update_device_symbol(dev_id, {"pin_template": json.loads(
            json.dumps(DEFAULT_PIN_TEMPLATE))})
        return dev_id

    def create_terminal_block(self, base_device_id, count, name="", cabinet_id=None,
                              mounting="cabinet", part_folder_id=None):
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
        label = (name or "").strip() or full["name"]
        return self.create_project_part(label, cabinet_id=cabinet_id, mounting=mounting,
                                        device_id=base_device_id, kind="device",
                                        part_folder_id=part_folder_id, quantity=count)

    # ---------- 插头 ----------
    def add_connector(self, device_id, model="", model_wire="", allow_extra=False,
                      plug_no=None):
        p = "glib" if self._is_global(device_id) else "main"
        dev_row = self.conn.execute(
            f"SELECT category, symbol_variant FROM {p}.devices WHERE id=?",
            (device_id,)).fetchone()
        n = self.conn.execute(
            f"SELECT COUNT(*) c FROM {p}.connectors WHERE device_id=?",
            (device_id,)).fetchone()["c"]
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
            (device_id, model, model_wire, plug_no, n))
        self.conn.commit()
        return cur.lastrowid

    def update_connector(self, connector_id, model=None, model_wire=None, plug_no=None):
        p = "glib" if self._is_global(connector_id) else "main"
        sets, args = [], []
        if model is not None:
            sets.append("model=?")
            args.append(model)
        if model_wire is not None:
            sets.append("model_wire=?")
            args.append(model_wire)
        if plug_no is not None:
            sets.append("plug_no=?")
            args.append(plug_no)
        if not sets:
            return
        args.append(connector_id)
        self.conn.execute(f"UPDATE {p}.connectors SET {', '.join(sets)} WHERE id=?", args)
        self.conn.commit()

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
        import json as _json
        text = "" if symbol is None else _json.dumps(symbol, ensure_ascii=False)
        self.conn.execute(f"UPDATE {p}.connectors SET symbol=? WHERE id=?",
                          (text, connector_id))
        self.conn.commit()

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

    def delete_connector(self, connector_id):
        p = "glib" if self._is_global(connector_id) else "main"
        self.conn.execute(f"DELETE FROM {p}.pins WHERE connector_id=?", (connector_id,))
        self.conn.execute(f"DELETE FROM {p}.connectors WHERE id=?", (connector_id,))
        self.conn.commit()

    # ---------- 引脚 ----------
    def add_pin(self, connector_id, number, name="", description="", definition=""):
        p = "glib" if self._is_global(connector_id) else "main"
        n = self.conn.execute(
            f"SELECT COUNT(*) c FROM {p}.pins WHERE connector_id=?",
            (connector_id,)).fetchone()["c"]
        cur = self.conn.execute(
            f"INSERT INTO {p}.pins(connector_id, number, name, description, definition, "
            "sort_order) VALUES(?,?,?,?,?,?)",
            (connector_id, number, name, description, definition, n))
        self.conn.commit()
        return cur.lastrowid

    def update_pin(self, pin_id, **fields):
        p = "glib" if self._is_global(pin_id) else "main"
        keys = [k for k in fields if k in ("number", "name", "description", "definition")]
        if not keys:
            return
        sql = f"UPDATE {p}.pins SET " + ", ".join(f"{k}=?" for k in keys) + " WHERE id=?"
        self.conn.execute(sql, [fields[k] for k in keys] + [pin_id])
        self.conn.commit()

    def delete_pin(self, pin_id):
        p = "glib" if self._is_global(pin_id) else "main"
        self.conn.execute(f"DELETE FROM {p}.pins WHERE id=?", (pin_id,))
        self.conn.commit()

    # ---------- 附件 ----------
    def add_attachment(self, device_id, filename, blob):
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

    def delete_attachment(self, attachment_id):
        p = "glib" if self._is_global(attachment_id) else "main"
        self.conn.execute(f"DELETE FROM {p}.attachments WHERE id=?", (attachment_id,))
        self.conn.commit()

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
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def create_part_folder(self, name, cabinet_id=None, mounting=None, parent_id=None):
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
            "SELECT id, name, elements, wires FROM pages ORDER BY id").fetchall()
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
        cur = self.conn.execute(
            "INSERT INTO pages(folder_id, name, sort_order) VALUES(?,?,?)", (folder_id, name, n))
        self.conn.commit()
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
        self.conn.execute("UPDATE pages SET wires=? WHERE id=?",
                          (json.dumps(wires, ensure_ascii=False), page_id))
        self.conn.commit()

    # ---------- 图纸存档 / 读档（正式版图纸，只读查看） ----------
    def create_page_archive(self, page_id, name=None):
        """把当前图纸存档为正式版（原样快照 elements/wires），返回存档 id。"""
        row = self.conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
        if row is None:
            return None
        import datetime
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        base = (name or row["name"] or "未命名图纸").strip() or "未命名图纸"
        cur = self.conn.execute(
            "INSERT INTO page_archives(page_id, name, elements, wires, created_at) "
            "VALUES(?,?,?,?,?)",
            (page_id, f"{base}（正式版 {stamp}）",
             row["elements"] or "[]", row["wires"] or "[]", stamp))
        self.conn.commit()
        return cur.lastrowid

    def list_page_archives(self, page_id=None):
        """列出存档（新→旧）；page_id=None 时列出全部图纸的存档。"""
        if page_id is None:
            rows = self.conn.execute(
                "SELECT id, page_id, name, created_at FROM page_archives "
                "ORDER BY id DESC").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id, page_id, name, created_at FROM page_archives "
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
        self.conn.execute("DELETE FROM page_archives WHERE id=?", (archive_id,))
        self.conn.commit()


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
        """返回全部页面 [{id, name, folder_name}]。"""
        rows = self.conn.execute(
            "SELECT p.id, p.name, f.name AS folder_name FROM pages p "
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
