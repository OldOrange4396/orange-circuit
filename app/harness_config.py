"""线束图默认参数：用 QSettings 持久化，设置窗口与线束图窗口共用。"""
from PySide6.QtCore import QSettings

from .theme import WIRE_LABEL_BLUE

NUM_DEFAULTS = {
    "image_w": 320,        # 插头图示块默认宽
    "image_h": 170,        # 插头图示块默认高
    "table_w": 470,        # 表格块默认宽
    "table_h": 0,          # 表格块默认高（0 = 按内容自动，不拉伸行高）
    "table_cols": 4,       # 表格列数（按列均衡分配引脚，任意 1..N）
    "pair_limit": 260,     # 图片块与表格块边缘之间的最大空隙
    "pair_gap": 8,         # 图片块与表格块之间的初始间距（像素）
    "label_max_dist": 160,  # 标注文字框中心到目标点的最大距离（px，约 40mm）
    "len_label_max_dist": 240,  # 线长标注可拖动最大距离（px，约 60mm）
    "bundle_arrow_size": 7,
    "conn_arrow_size": 7,
    "frame_w": 1188,       # 新建图纸的默认图框宽（像素，不影响已有图纸）
    "frame_h": 840,        # 新建图纸的默认图框高（像素，不影响已有图纸）
    "title_block_w": 720,    # 线束图右下角标题栏宽度（像素）
    "title_block_h": 160,     # 图框右下角标题栏高度（像素，8 行标准表格）
    "grid_on": 0,          # 线束图不绘制背景网格（保留字段兼容旧配置）
    "grid_step": 5,        # 网格间距（mm，保留字段，不再用于吸附）
}

TEXT_DEFAULTS = {
    "frame_project": "项目名称",
    "frame_no": "HW-0001",
    "frame_designer": "",
    "frame_checker": "",
    "frame_date": "",
    "draw_shortcut": "F8",       # 电缆绘制快捷键：与原理图画线保持同一键位
    "title_text_color": "#000000",   # 纸面左上角标题条文字颜色
    # 32：线束颜色（绘图色，#hex）。空 = 默认（手画黑实线 / 自动蓝虚线）。
    # 顶部操作栏色块写入；与原理图标注颜色无关，只决定线条本身的颜色。
    "bundle_color": "",
}


def num(key, default=None):
    """读取数值设置；非法值回退默认值。"""
    fallback = NUM_DEFAULTS.get(key, 0) if default is None else default

    def _norm(v, d):
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return int(d)

    val = QSettings().value("harness/" + key, fallback)
    out = _norm(val, fallback)
    if key == "table_cols":
        # 列数完全跟设置走：任意 1..N，不再限制为 4 的倍数
        out = max(1, out)
    if key == "grid_on":
        out = 1 if out else 0
    if key == "grid_step":
        out = max(1, min(100, out))
    if key in ("image_w", "image_h", "table_w", "pair_limit", "pair_gap",
               "frame_w", "frame_h"):
        out = max(0 if key == "pair_gap" else 40, out)
    if key in ("label_max_dist", "len_label_max_dist"):
        out = max(40, min(2000, out))
    if key in ("bundle_arrow_size", "conn_arrow_size"):
        out = max(2, min(30, out))
    if key == "title_block_w":
        out = max(240, min(2400, out))
    if key == "title_block_h":
        out = max(160, min(1000, out))
    if key == "table_h":
        out = max(0, out)
    return out


def text(key, default=None):
    fallback = TEXT_DEFAULTS.get(key, "") if default is None else default
    val = QSettings().value("harness/" + key, fallback)
    return fallback if val is None else str(val)


def set_num(key, value):
    QSettings().setValue("harness/" + key, int(value))


def set_text(key, value):
    QSettings().setValue("harness/" + key, str(value or ""))


# ---------- 表格样式（右键“表格样式…”，全局通用） ----------
TABLE_DEFAULTS = {
    "table_ratio": "3:5:3:2",    # 四列宽度比例（引脚号:线号:线径:颜色）
    "table_col_widths": "",      # 逐列权重（N×4，逗号分隔；空 = 用四列比例按组循环）
    "table_head_pt": 9.5,        # 表头字号（pt，100% 时）
    "table_body_pt": 9.5,        # 正文字号（pt，100% 时）
    "table_row_factor": 2.3,     # 行高系数（行高 = 正文字高 × 系数）
}
TABLE_RATIO_MIN, TABLE_RATIO_MAX = 0.1, 50.0
TABLE_PT_MIN, TABLE_PT_MAX = 5.0, 40.0
TABLE_ROW_FACTOR_MIN, TABLE_ROW_FACTOR_MAX = 1.0, 6.0


def float_num(key, default):
    """读取浮点设置；非法值回退默认值。"""
    try:
        return float(QSettings().value("harness/" + key, default))
    except (TypeError, ValueError):
        return float(default)


def parse_ratio(text, fallback=(3.0, 5.0, 3.0, 2.0)):
    """把 "3:5:3:2" / "30%,50%,30%,20%" / "3,5,3,2" 解析成 4 个正数。"""
    raw = str(text or "").replace("%", "").replace(",", ":").split(":")
    out = []
    for item in raw:
        try:
            out.append(float(item.strip()))
        except (TypeError, ValueError):
            return list(fallback)
    if len(out) != 4 or any(v <= 0 for v in out):
        return list(fallback)
    return [max(TABLE_RATIO_MIN, min(TABLE_RATIO_MAX, v)) for v in out]


def table_style():
    """当前全局表格样式：列比例、逐列权重、表头与正文字号。"""
    ratio = parse_ratio(QSettings().value("harness/table_ratio",
                                         TABLE_DEFAULTS["table_ratio"]))
    return {
        "ratio": ratio,
        "col_widths": parse_col_widths(text("table_col_widths",
                                            TABLE_DEFAULTS["table_col_widths"])),
        "head_pt": max(TABLE_PT_MIN, min(TABLE_PT_MAX,
                                        float_num("table_head_pt",
                                                  TABLE_DEFAULTS["table_head_pt"]))),
        "body_pt": max(TABLE_PT_MIN, min(TABLE_PT_MAX,
                                        float_num("table_body_pt",
                                                  TABLE_DEFAULTS["table_body_pt"]))),
        "row_factor": max(TABLE_ROW_FACTOR_MIN,
                          min(TABLE_ROW_FACTOR_MAX,
                              float_num("table_row_factor",
                                        TABLE_DEFAULTS["table_row_factor"]))),
    }


def parse_col_widths(value):
    """解析逐列权重（list 或 "w0,w1,..."）；非法项直接丢弃，全非法返回 []。"""
    if isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        raw = str(value or "").replace(";", ",").split(",")
    out = []
    for item in raw:
        try:
            v = float(item)
        except (TypeError, ValueError):
            return []
        if v <= 0:
            return []
        # 逐列权重是相对值（表格样式窗口存的是像素宽），不能按比例上限截断，
        # 否则宽列会被压到上限、保存后各列又被拉匀。
        out.append(max(TABLE_RATIO_MIN, v))
    return out


def ratio_widths(ratio, total=214.0):
    """四列比例 → 列宽基准像素（总和保持与默认列宽一致）。"""
    vals = parse_ratio(":".join(str(v) for v in (ratio or [])))
    unit = float(total) / max(0.1, sum(vals))
    return [max(10, int(round(v * unit))) for v in vals]


def set_table_style(ratio=None, head_pt=None, body_pt=None, row_factor=None,
                    col_widths=None):
    """保存全局表格样式（只写传入的字段，其余保持不变）。"""
    if ratio is not None:
        vals = parse_ratio(":".join(str(v) for v in ratio))
        set_text("table_ratio", ":".join(f"{v:g}" for v in vals))
    if col_widths is not None:
        vals = parse_col_widths(col_widths)
        set_text("table_col_widths", ",".join(f"{v:g}" for v in vals))
    if head_pt is not None:
        QSettings().setValue("harness/table_head_pt",
                             max(TABLE_PT_MIN, min(TABLE_PT_MAX, float(head_pt))))
    if body_pt is not None:
        QSettings().setValue("harness/table_body_pt",
                             max(TABLE_PT_MIN, min(TABLE_PT_MAX, float(body_pt))))
    if row_factor is not None:
        QSettings().setValue("harness/table_row_factor",
                             max(TABLE_ROW_FACTOR_MIN,
                                 min(TABLE_ROW_FACTOR_MAX, float(row_factor))))


def last_card_scale():
    """最近一次卡片整体缩放比例（小数，0.5..3）；新拖入的插头默认沿用。"""
    try:
        val = float(QSettings().value("harness/last_card_scale", 1.0))
    except (TypeError, ValueError):
        val = 1.0
    return max(0.5, min(3.0, val))


def set_last_card_scale(value):
    try:
        val = max(0.5, min(3.0, float(value)))
    except (TypeError, ValueError):
        return
    QSettings().setValue("harness/last_card_scale", round(val, 3))


# ---------- 标注样式（连接点 / 线束 / 长度，全局通用） ----------
ANNOTATION_KINDS = ("bundle", "conn", "length")
ANNOTATION_LABELS = {
    "bundle": "线束（电线）标注",
    "conn": "连接点标注",
    "length": "长度标注",
}
ANNOTATION_DEFAULTS = {
    "bundle": {"font": "Microsoft YaHei", "pt": 9.5, "color": WIRE_LABEL_BLUE},
    "conn": {"font": "Microsoft YaHei", "pt": 9.0, "color": "#d32f2f"},
    "length": {"font": "Microsoft YaHei", "pt": 8.5, "color": "#000000"},
}
ANNOTATION_PT_MIN, ANNOTATION_PT_MAX = 5.0, 40.0


def annotation_style(kind):
    """读某一类标注的字体 / 字号 / 颜色。"""
    base = ANNOTATION_DEFAULTS.get(kind, ANNOTATION_DEFAULTS["bundle"])
    font = text("annot_%s_font" % kind, base["font"])
    color = text("annot_%s_color" % kind, base["color"]) or base["color"]
    try:
        pt = float(QSettings().value("harness/annot_%s_pt" % kind, base["pt"]))
    except (TypeError, ValueError):
        pt = base["pt"]
    return {
        "font": font or base["font"],
        "pt": max(ANNOTATION_PT_MIN, min(ANNOTATION_PT_MAX, pt)),
        "color": color,
        **{key: QSettings().value(f"harness/annot_{kind}_{key}", False, type=bool)
           for key in ("bold", "italic", "underline")},
    }


def set_annotation_style(kind, font=None, pt=None, color=None, *, bold=None, italic=None,
                         underline=None):
    """保存某一类标注样式（只写传入字段）。"""
    if kind not in ANNOTATION_DEFAULTS:
        return
    if font is not None:
        set_text("annot_%s_font" % kind, font)
    if color is not None:
        set_text("annot_%s_color" % kind, color)
    for key, value in (("bold", bold), ("italic", italic), ("underline", underline)):
        if value is not None:
            QSettings().setValue(f"harness/annot_{kind}_{key}", bool(value))
    if pt is not None:
        try:
            v = max(ANNOTATION_PT_MIN, min(ANNOTATION_PT_MAX, float(pt)))
        except (TypeError, ValueError):
            return
        QSettings().setValue("harness/annot_%s_pt" % kind, v)


# ---------- 线束图快捷键（工具栏功能 + 导出，全部可录制） ----------
HARNESS_ACTIONS = (
    ("select", "选择模式", ""),
    ("draw", "电缆绘制", "D"),
    ("ortho", "正交模式", ""),
    ("note", "线束备注", ""),
    ("conn_note", "连接点标注", ""),
    ("delete", "删除选中", "Del"),
    ("fit", "缩放适配", ""),
    ("settings", "线束设置", ""),
    ("export_pdf", "导出 PDF", ""),
    ("export_dxf", "导出 DXF", ""),
    ("export_list", "导出清单 XLSX", ""),
)


def harness_shortcut(action):
    """读某个线束功能的快捷键。

    只要 QSettings 里存在该键（哪怕值为空串）就以存储值为准，
    这样设置页「清除」后的“未设置”状态在重开工程时仍然是空绑定。
    draw 兼容旧字段 draw_shortcut。
    """
    default = next((d for k, _l, d in HARNESS_ACTIONS if k == action), "")
    settings = QSettings()
    key = "harness/shortcut_" + action
    if settings.contains(key):
        return str(settings.value(key) or "")
    if action == "draw":
        legacy = "harness/draw_shortcut"
        if settings.contains(legacy):
            return str(settings.value(legacy) or "")
    return default


def set_harness_shortcut(action, sequence):
    set_text("shortcut_" + action, sequence)



def snapshot():
    out = {k: num(k) for k in NUM_DEFAULTS}
    out.update({k: text(k) for k in TEXT_DEFAULTS})
    return out


# 线束图内部仍以像素存尺寸（便于和画布坐标一致）；界面统一按 mm 显示。
# 换算基准与图纸一致：1 mm = 4 px（默认图框 1188×840 px 即 297×210 mm，A4 横向）。
PX_PER_MM = 4.0


def px_to_mm(px):
    """像素 → 毫米（界面显示用）。"""
    try:
        return float(px) / PX_PER_MM
    except (TypeError, ValueError):
        return 0.0


def mm_to_px(mm):
    """毫米 → 像素（内部存储用）。"""
    try:
        return int(round(float(mm) * PX_PER_MM))
    except (TypeError, ValueError):
        return 0

