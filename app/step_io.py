"""STP / STEP（ISO 10303-21）轻量解析：抽取实体表面多边形。

只做几何读取，不依赖第三方库：
- 逐实例扫描（跳过字符串里的分号），支持复杂实例 ``#n=( A(...) B(...) )``；
- 读取 CARTESIAN_POINT / VERTEX_POINT / EDGE_CURVE / EDGE_LOOP /
  ADVANCED_FACE，把每个面的外边界还原成三维多边形；
- 支持 AP203 / AP214 / AP242 常见结构：
  ADVANCED_BREP_SHAPE_REPRESENTATION、MANIFOLD_SOLID_BREP、CLOSED_SHELL、
  SHAPE_REPRESENTATION_RELATIONSHIP、ITEM_DEFINED_TRANSFORMATION、
  CARTESIAN_TRANSFORMATION_OPERATOR_3D、B_SPLINE 曲面（法线退回 Newell）；
- 解析单位（mm / cm / m / inch / mil），统一换算成 mm；
- 沿装配 / 子装配关系链应用坐标变换，让各实体回落到同一坐标系；
- 出错时给出可读原因（识别到多少实体 / 点 / 面 / 壳）。

导出的是「足够画图」的近似几何：曲面边按端点直连（不细分），
对柜内布局投影与三维示意已经够用。
"""
import gzip
import json
import math
import re

_REF = re.compile(r"#(\d+)")
_NUM = re.compile(r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[Ee][-+]?\d+)?")
_KIND = re.compile(r"^([A-Z0-9_]+)\s*\(")

MAX_ENTITIES = 800000
MAX_POINTS = 200000
MAX_MESH_FACES = 6000
MERGE_TOL = 1e-4


# ========================================================================
# 向量 / 矩阵工具
# ========================================================================
def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(v):
    length = math.sqrt(_dot(v, v))
    if length < 1e-12:
        return (0.0, 0.0, 1.0)
    return (v[0] / length, v[1] / length, v[2] / length)


def basis_from_normal(normal):
    """由法线构造正交基：u / v 为投影平面内的两轴，w 为深度轴。"""
    w = _norm(normal)
    helper = (0.0, 0.0, 1.0) if abs(w[2]) < 0.9 else (1.0, 0.0, 0.0)
    u = _norm(_cross(helper, w))
    v = _cross(w, u)
    return u, v, w


def _newell(poly):
    nx = ny = nz = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0, z0 = poly[i]
        x1, y1, z1 = poly[(i + 1) % n]
        nx += (y0 - y1) * (z0 + z1)
        ny += (z0 - z1) * (x0 + x1)
        nz += (x0 - x1) * (y0 + y1)
    return _norm((nx, ny, nz))


def _identity():
    return [[1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0]]


def _mat_apply(m, p):
    return (m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + m[0][3],
            m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + m[1][3],
            m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + m[2][3])


def _mat_vec(m, v):
    return (m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
            m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
            m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2])


def _mat_mul(a, b):
    out = [[0.0] * 4 for _ in range(3)]
    for i in range(3):
        for j in range(4):
            out[i][j] = (a[i][0] * b[0][j] + a[i][1] * b[1][j]
                         + a[i][2] * b[2][j] + (a[i][3] if j == 3 else 0.0))
    return out


def _mat_inv_rigid(m):
    """刚体矩阵求逆（旋转正交 + 平移）。"""
    r = [[m[j][i] for j in range(3)] for i in range(3)]
    t = (m[0][3], m[1][3], m[2][3])
    inv_t = (-(r[0][0] * t[0] + r[0][1] * t[1] + r[0][2] * t[2]),
             -(r[1][0] * t[0] + r[1][1] * t[1] + r[1][2] * t[2]),
             -(r[2][0] * t[0] + r[2][1] * t[1] + r[2][2] * t[2]))
    return [r[0] + [inv_t[0]], r[1] + [inv_t[1]], r[2] + [inv_t[2]]]


def _mat_from_axes(origin, z_axis, x_hint):
    z = _norm(z_axis or (0.0, 0.0, 1.0))
    xh = x_hint or (1.0, 0.0, 0.0)
    x = _sub(xh, (z[0] * _dot(xh, z), z[1] * _dot(xh, z), z[2] * _dot(xh, z)))
    if math.sqrt(_dot(x, x)) < 1e-9:
        helper = (1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0)
        x = _sub(helper, (z[0] * _dot(helper, z), z[1] * _dot(helper, z),
                          z[2] * _dot(helper, z)))
    x = _norm(x)
    y = _cross(z, x)
    o = origin or (0.0, 0.0, 0.0)
    return [[x[0], y[0], z[0], o[0]],
            [x[1], y[1], z[1], o[1]],
            [x[2], y[2], z[2], o[2]]]


# ========================================================================
# 文本扫描
# ========================================================================
def _stitch_segments(segs, tol=MERGE_TOL):
    """A3：把一组折线段按端点首尾相接拼成一个环。

    STEP 的 EDGE_LOOP 按惯例是有序的，但不少导出器（尤其带圆角的零件）
    会把 ORIENTED_EDGE 打乱顺序写。直接按文件顺序连点会让多边形来回穿越
    整个零件，三角化后就是一堆横穿模型的细长尖刺（截图里的“乱飞的三角”）。
    这里按端点匹配把线段重新串起来，顺序/正反向都能还原出正确轮廓。
    """
    segs = [list(s) for s in (segs or []) if len(s) >= 2]
    if not segs:
        return []

    def _close(a, b):
        return max(abs(a[i] - b[i]) for i in range(3)) <= tol

    out = segs[0]
    rest = segs[1:]
    progress = True
    while rest and progress:
        progress = False
        for i, seg in enumerate(rest):
            if _close(out[-1], seg[0]):
                out = out + seg[1:]
                del rest[i]
                progress = True
                break
            if _close(out[-1], seg[-1]):
                out = out + list(reversed(seg))[1:]
                del rest[i]
                progress = True
                break
            if _close(out[0], seg[-1]):
                out = seg[:-1] + out
                del rest[i]
                progress = True
                break
            if _close(out[0], seg[0]):
                out = list(reversed(seg))[:-1] + out
                del rest[i]
                progress = True
                break
    return out


def _decode_text(raw):
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="ignore")
    if raw[:4] == b"\x00\x00\xfe\xff":
        return raw.decode("utf-32", errors="ignore")
    if b"\x00" in raw[:400]:
        try:
            return raw.decode("utf-16-le", errors="ignore")
        except Exception:
            pass
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="ignore")


def _split_statements(text):
    """按引号外的分号切分实例（名字字符串允许包含 ;）。"""
    out = []
    start = 0
    in_quote = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "'":
            if in_quote and i + 1 < n and text[i + 1] == "'":
                i += 2
                continue
            in_quote = not in_quote
        elif ch == ";" and not in_quote:
            out.append(text[start:i])
            start = i + 1
        i += 1
    if start < n:
        out.append(text[start:])
    return out


def _split_parts(inner):
    """把复杂实例内部 `K1(...) K2(...)` 按顶层拆成 [(kind, args)]。"""
    parts = []
    i = 0
    n = len(inner)
    while i < n:
        while i < n and inner[i] in " \t\r\n,":
            i += 1
        m = re.match(r"([A-Z0-9_]+)\s*\(", inner[i:])
        if not m:
            break
        kind = m.group(1)
        j = i + m.end() - 1          # 指向 '('
        depth = 0
        k = j
        while k < n:
            if inner[k] == "(":
                depth += 1
            elif inner[k] == ")":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        args = inner[j + 1:k]
        parts.append((kind, args))
        i = k + 1
    return parts


def _scan_instances(text):
    """返回 {id: {"kind", "args", "body", "parts"}}；支持复杂实例。"""
    out = {}
    for chunk in _split_statements(text):
        m = re.match(r"\s*#(\d+)\s*=\s*(.*?)\s*$", chunk, re.S)
        if not m:
            continue
        eid = int(m.group(1))
        body = m.group(2).strip()
        if not body:
            continue
        parts = []
        if body.startswith("("):
            inner = body[1:-1] if body.endswith(")") else body[1:]
            parts = _split_parts(inner)
            kind = parts[0][0] if parts else "COMPLEX"
            args = body
        else:
            km = re.match(r"([A-Z0-9_]+)\s*\((.*)\)\s*$", body, re.S)
            if not km:
                continue
            kind, args = km.group(1), km.group(2)
        out[eid] = {"kind": kind, "args": args, "body": body, "parts": parts}
        if len(out) > MAX_ENTITIES:
            break
    return out


def _numbers(text):
    """取最后一个括号组里的数字：跳过名字字符串里可能出现的数字。"""
    groups = re.findall(r"\(([^()]*)\)", text)
    return [float(v) for v in _NUM.findall(groups[-1] if groups else text)]


def _refs(text):
    return [int(v) for v in _REF.findall(text)]


def _first_ref(text):
    found = _REF.search(text)
    return int(found.group(1)) if found else None


def _bool_true(text):
    """STEP 布尔：.T. / .F. / $；缺省按 True。"""
    upper = text.upper()
    if ".F." in upper:
        return False
    return True


_LENGTH_UNITS = {
    "MILLIMETRE": 1.0, "MILLIMETER": 1.0, "MM": 1.0,
    "CENTIMETRE": 10.0, "CENTIMETER": 10.0, "CM": 10.0,
    "METRE": 1000.0, "METER": 1000.0, "M": 1000.0,
    "INCH": 25.4, "IN": 25.4, "FOOT": 304.8, "FT": 304.8,
    "MIL": 0.0254, "MICROMETRE": 0.001, "MICROMETER": 0.001,
}
_SI_PREFIX = {
    "MILLI": 1.0, "CENTI": 10.0, "DECI": 100.0, "KILO": 1000000.0,
    "MICRO": 0.001, "NANO": 0.000001, "": 1000.0,
}


def _unit_scale(text):
    """返回把文件长度换算成 mm 的比例。"""
    upper = text.upper()
    m = re.search(r"CONVERSION_BASED_UNIT\s*\(\s*'([^']+)'", upper)
    if m:
        name = m.group(1).strip()
        for key, val in _LENGTH_UNITS.items():
            if key in name:
                return val
    m = re.search(r"SI_UNIT\s*\(\s*(\.\w+\.|\$)\s*,\s*\.METRE\.", upper)
    if m:
        prefix = m.group(1).strip(".")
        if prefix == "$":
            return 1000.0
        return _SI_PREFIX.get(prefix, 1.0)
    if re.search(r"SI_UNIT\s*\(\s*\.MILLI\.", upper):
        return 1.0
    return 1.0


# ========================================================================
# 解析
# ========================================================================
def parse_step(path, *, exterior_only=False):
    """读取 STEP 面环。外形模式保留外壳并跳过明确标记的封闭内腔。"""
    with open(path, "rb") as handle:
        return parse_step_bytes(handle.read(), exterior_only=exterior_only)


def _assembly_occurrences(entities):
    """返回装配关系的编号及其 (父产品定义, 子产品定义)。"""
    shape_definitions = {}
    products_by_rep = {}
    contexts = []
    for eid, ent in entities.items():
        kind = ent["kind"]
        if kind == "PRODUCT_DEFINITION_SHAPE":
            shape_definitions[eid] = _first_ref(ent["args"])
        elif kind == "SHAPE_DEFINITION_REPRESENTATION":
            refs = _refs(ent["args"])
            if len(refs) >= 2:
                products_by_rep[refs[1]] = refs[0]
        elif kind == "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION":
            refs = _refs(ent["args"])
            if len(refs) >= 2:
                contexts.append((refs[0], refs[1]))
    product_by_rep = {rep: shape_definitions.get(shape)
                      for rep, shape in products_by_rep.items()}
    occurrences = {}
    for relation, shape in contexts:
        usage = entities.get(shape_definitions.get(shape))
        if usage and usage["kind"] in ("NEXT_ASSEMBLY_USAGE_OCCURRENCE",
                                      "ASSEMBLY_COMPONENT_USAGE"):
            refs = _refs(usage["args"])
            if len(refs) >= 2:
                occurrences[relation] = tuple(refs[:2])
    return occurrences, product_by_rep


def parse_step_bytes(raw, *, exterior_only=False):
    text = _decode_text(raw)
    entities = _scan_instances(text)
    if not entities:
        raise ValueError("文件不是有效的 STP / STEP 文本（未找到任何 #编号 = 实体定义）。")
    scale = _unit_scale(text)
    occurrences, product_by_rep = _assembly_occurrences(entities)

    points = {}
    directions = {}
    vertices = {}
    edges = {}
    circles = {}             # CIRCLE -> (axis2_ref, radius)
    loops = {}
    bounds = {}
    face_entries = {}        # fid -> (bound_ids, surface_id)
    placements = {}          # AXIS2_PLACEMENT_3D -> matrix
    transforms = {}          # ITEM_DEFINED_TRANSFORMATION / 变换算子 -> matrix
    transform_axes = {}      # ITEM_DEFINED_TRANSFORMATION -> (起点坐标系, 目标坐标系)
    reps = {}                # rep -> item refs
    shells = {}              # shell -> face refs
    solids = {}              # solid -> outer shell refs
    relationships = []       # (child_rep, parent_rep, transform_ref)
    mapped_items = {}        # MAPPED_ITEM -> (rep_map_ref, target_axis_ref)
    rep_maps = {}            # REPRESENTATION_MAP -> (origin_axis_ref, mapped_rep)
    extra_links = []         # (child_rep, parent_rep, local_matrix)

    # 分阶段扫描：实体在文件里的先后顺序不可靠（不少 CAD 会先写 VERTEX_POINT
    # 再写 CARTESIAN_POINT），单遍扫描会得到「0 个顶点 → 所有边/面都解析不出」。
    # 阶段 0：点 / 方向；阶段 1：顶点、边、环、面、坐标系；阶段 2：装配变换与关系。
    _late_kinds = ("ITEM_DEFINED_TRANSFORMATION",
                   "CARTESIAN_TRANSFORMATION_OPERATOR_3D",
                   "CARTESIAN_TRANSFORMATION_OPERATOR",
                   "SHAPE_REPRESENTATION_RELATIONSHIP",
                   "REPRESENTATION_RELATIONSHIP")
    stage0, stage1, stage2 = [], [], []
    for eid, ent in entities.items():
        kind = ent["kind"]
        if kind in ("CARTESIAN_POINT", "DIRECTION"):
            stage0.append((eid, ent))
        elif kind in _late_kinds:
            stage2.append((eid, ent))
        else:
            stage1.append((eid, ent))

    # 装配关系可出现在其变换定义之前，先完成所有变换，再读取关系。
    stage2.sort(key=lambda item: item[1]["kind"] in (
        "SHAPE_REPRESENTATION_RELATIONSHIP", "REPRESENTATION_RELATIONSHIP"))
    for eid, ent in stage0 + stage1 + stage2:
        kind = ent["kind"]
        args = ent["args"]
        if kind == "CARTESIAN_POINT":
            vals = _numbers(args)
            if len(vals) >= 2:
                points[eid] = (vals[0], vals[1],
                               vals[2] if len(vals) > 2 else 0.0)
        elif kind == "DIRECTION":
            vals = _numbers(args)
            if len(vals) >= 3:
                directions[eid] = (vals[0], vals[1], vals[2])
        elif kind == "VERTEX_POINT":
            ref = _first_ref(args)
            if ref in points:
                vertices[eid] = points[ref]
        elif kind == "EDGE_CURVE":
            refs = _refs(args)
            if len(refs) >= 2:
                edges[eid] = (refs[0], refs[1],
                              _bool_true(args.rsplit(",", 1)[-1]),
                              refs[2] if len(refs) > 2 else None)
        elif kind == "CIRCLE":
            refs = _refs(args)
            nums = _numbers(args)
            if refs and nums:
                circles[eid] = (refs[0], abs(nums[-1]))
        elif kind in ("EDGE_LOOP", "POLY_LOOP"):
            loops[eid] = _refs(args)
        elif kind in ("FACE_OUTER_BOUND", "FACE_BOUND"):
            ref = _first_ref(args)
            if ref is not None:
                bounds[eid] = ref
        elif kind in ("ADVANCED_FACE", "FACE_SURFACE"):
            refs = _refs(args)
            if refs:
                face_entries[eid] = (refs[:-1], refs[-1])
        elif kind == "FACE":
            face_entries[eid] = (_refs(args), None)
        elif kind == "AXIS2_PLACEMENT_3D":
            refs = _refs(args)
            origin = points.get(refs[0]) if len(refs) >= 1 else (0.0, 0.0, 0.0)
            z_axis = directions.get(refs[1]) if len(refs) >= 2 else (0.0, 0.0, 1.0)
            x_hint = directions.get(refs[2]) if len(refs) >= 3 else (1.0, 0.0, 0.0)
            placements[eid] = _mat_from_axes(origin, z_axis, x_hint)
        elif kind == "MAPPED_ITEM":
            refs = _refs(args)
            mapped_items[eid] = (refs[0] if refs else None,
                                 refs[1] if len(refs) > 1 else None)
        elif kind == "REPRESENTATION_MAP":
            refs = _refs(args)
            # B1：REPRESENTATION_MAP 的实参顺序各导出器不一致（ISO 约定是
            # (source=被映射的 representation, target=原点坐标系)，但不少
            # Creo/SW 文件写成 (原点坐标系, representation)）。这里按实体类型
            # 判断而不是按位置，两种写法都能取到正确的一对。
            axis_ref = rep_ref = None
            for ref in refs:
                if ref in placements:
                    axis_ref = ref
                elif rep_ref is None:
                    rep_ref = ref
            if axis_ref is None and len(refs) >= 2:
                axis_ref = refs[1]
            if rep_ref is None and refs:
                rep_ref = refs[0]
            rep_maps[eid] = (axis_ref, rep_ref)
        elif kind == "ITEM_DEFINED_TRANSFORMATION":
            refs = _refs(args)
            if len(refs) >= 2:
                # 先计算从 item_1 到 item_2 的变换，建装配树时再确定子到父的方向。
                m1 = placements.get(refs[0], _identity())
                m2 = placements.get(refs[1], _identity())
                transforms[eid] = _mat_mul(m2, _mat_inv_rigid(m1))
                transform_axes[eid] = (refs[0], refs[1])
        elif kind in ("CARTESIAN_TRANSFORMATION_OPERATOR_3D",
                      "CARTESIAN_TRANSFORMATION_OPERATOR"):
            refs = _refs(args)
            axis1 = directions.get(refs[0]) if len(refs) >= 1 else (0.0, 0.0, 1.0)
            axis2 = directions.get(refs[1]) if len(refs) >= 2 else (1.0, 0.0, 0.0)
            origin = points.get(refs[2]) if len(refs) >= 3 else (0.0, 0.0, 0.0)
            transforms[eid] = _mat_from_axes(origin, axis1, axis2)
        elif kind in ("CLOSED_SHELL", "OPEN_SHELL"):
            shells[eid] = _refs(args)
        elif kind == "ORIENTED_CLOSED_SHELL":
            refs = _refs(args)
            if refs:
                shells[eid] = shells.get(refs[0], [])
        elif kind in ("MANIFOLD_SOLID_BREP", "FACETED_BREP", "BREP_WITH_VOIDS"):
            solids[eid] = _refs(args)
        elif kind == "SHELL_BASED_SURFACE_MODEL":
            solids[eid] = _refs(args)
        elif kind in ("ADVANCED_BREP_SHAPE_REPRESENTATION",
                      "FACETED_BREP_SHAPE_REPRESENTATION",
                      "MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
                      "GEOMETRICALLY_BOUNDED_WIREFRAME_SHAPE_REPRESENTATION",
                      "SHAPE_REPRESENTATION"):
            refs = _refs(args)
            # B1：不再盲目丢掉最后一个引用。SHAPE_REPRESENTATION 末尾通常是
            # 几何上下文，但也有导出器把零件实体放在最后，丢掉就等于整块零件
            # 失去装配位置（落到原点 / 飞出）。上下文与实体 id 不会重号，
            # 一并收进来没有副作用。
            reps[eid] = refs
        elif kind in ("SHAPE_REPRESENTATION_RELATIONSHIP",
                      "REPRESENTATION_RELATIONSHIP"):
            refs = _refs(args)
            for sub_kind, sub_args in ent["parts"]:
                if sub_kind == "REPRESENTATION_RELATIONSHIP":
                    refs = _refs(sub_args)
                    break
            if len(refs) >= 2:
                tref = None
                for sub_kind, sub_args in ent["parts"]:
                    if sub_kind == "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION":
                        sub_refs = _refs(sub_args)
                        tref = sub_refs[0] if sub_refs else None
                if tref is not None:
                    rep1, rep2 = refs[:2]
                    local = transforms.get(tref, _identity())
                    source, target = transform_axes.get(tref, (None, None))
                    first, second = reps.get(rep1, ()), reps.get(rep2, ())
                    forward = source in first and target in second
                    backward = source in second and target in first
                    products = (product_by_rep.get(rep1), product_by_rep.get(rep2))
                    occurrence = occurrences.get(eid)
                    # 坐标系的归属只确定变换方向。装配实例的产品关系确定谁是父级。
                    if occurrence is not None and occurrence == products:
                        child, parent = rep2, rep1
                        invert = forward or not backward
                    elif occurrence is not None and occurrence == products[::-1]:
                        child, parent = rep1, rep2
                        invert = backward and not forward
                    elif forward and not backward:
                        child, parent, invert = rep1, rep2, False
                    else:
                        child, parent, invert = rep2, rep1, True
                    if invert:
                        local = _mat_inv_rigid(local)
                    extra_links.append((child, parent, local))
                else:
                    relationships.append((refs[1], refs[0], None))

    # ---------- MAPPED_ITEM（Creo 装配实例映射） ----------
    item_parent = {}
    for rep, items in reps.items():
        for it in items:
            item_parent.setdefault(it, rep)
    for mid, (map_ref, target_axis) in mapped_items.items():
        parent = item_parent.get(mid)
        origin_axis, mapped_rep = rep_maps.get(map_ref, (None, None))
        if parent is None or mapped_rep is None:
            continue
        mt = placements.get(target_axis) if target_axis is not None else None
        mo = placements.get(origin_axis) if origin_axis is not None else None
        if mt is not None and mo is not None:
            local = _mat_mul(mt, _mat_inv_rigid(mo))
        else:
            local = _identity()
        extra_links.append((mapped_rep, parent, local))

    # ---------- 壳 → 面 ----------
    # ORIENTED_CLOSED_SHELL 可能先于被引用的 CLOSED_SHELL 出现，单遍扫描会拿到
    # 空壳；这里补一遍解析，避免实体内部腔体（BREP_WITH_VOIDS 的 void 壳）的
    # 面失去实体归属。
    for eid, ent in entities.items():
        if ent["kind"] == "ORIENTED_CLOSED_SHELL" and not shells.get(eid):
            refs = _refs(ent["args"])
            if refs:
                shells[eid] = shells.get(refs[0], [])
    face_solid = {}
    outer_faces = set()
    void_faces = set()
    for sid, refs in solids.items():
        for index, shell_ref in enumerate(refs):
            for fid in shells.get(shell_ref, []):
                face_solid[fid] = sid
                if index > 0 and entities[sid]["kind"] == "BREP_WITH_VOIDS":
                    void_faces.add(fid)
                else:
                    outer_faces.add(fid)

    # ---------- 装配变换链 ----------
    root_children = ({child for child, _parent, _t in relationships}
                     | {child for child, _parent, _m in extra_links})
    ordered = []

    def visit(rep, depth=0):
        if rep in ordered or depth > 120:
            return
        ordered.append(rep)
        for child, parent, tref in relationships:
            if parent == rep:
                visit(child, depth + 1)

    roots = [rep for rep in reps if rep not in root_children]
    if not roots:
        roots = list(reps)[:1]
    for rep in roots:
        visit(rep)

    full = {}
    for rep in roots:
        full[rep] = _identity()
    changed = True
    guard = 0
    while changed and guard < 200:
        changed = False
        guard += 1
        for child, parent, tref in relationships:
            if parent in full and child not in full:
                local = transforms.get(tref, _identity()) if tref is not None \
                    else _identity()
                full[child] = _mat_mul(full[parent], local)
                changed = True

    # ---------- 多实例展开 ----------
    # 同一子装配可能被多个父装配引用（阵列 / 多次插入），只保留一个 full[rep]
    # 会让其它实例共用第一个实例的位置。这里按装配树逐个实例展开。
    children_map = {}
    for child, parent, tref in relationships:
        local = transforms.get(tref, _identity()) if tref is not None \
            else _identity()
        children_map.setdefault(parent, []).append((child, local))
    for child, parent, local in extra_links:
        children_map.setdefault(parent, []).append((child, local))

    inst_mats = {}
    seen_inst = set()

    def walk(rep, matrix, depth, path):
        if depth > 60 or len(seen_inst) > 4000:
            return
        key = (rep, tuple(round(v, 4) for row in matrix for v in row))
        if key in seen_inst:
            return
        seen_inst.add(key)
        inst_mats.setdefault(rep, []).append(matrix)
        for child, local in children_map.get(rep, []):
            if child in path:
                continue
            walk(child, _mat_mul(matrix, local), depth + 1,
                 path | {child})

    for rep in roots:
        walk(rep, _identity(), 0, {rep})

    def matrices_for(rep):
        mats = inst_mats.get(rep)
        if not mats:
            return [full.get(rep, _identity())]
        # B1：同一实例可能同时出现在 SHAPE_REPRESENTATION_RELATIONSHIP 与
        # MAPPED_ITEM 两条链上，重复的矩阵会让同一块零件画两遍（重叠处发黑、
        # 边缘出现重影）。按四舍五入后的矩阵去重，保留首次出现的位置。
        out = []
        seen = set()
        for m in mats:
            key = tuple(round(v, 4) for row in m for v in row)
            if key in seen:
                continue
            seen.add(key)
            out.append(m)
        return out

    # ---------- 面 → 点 ----------
    def arc_points(matrix, radius, p1, p2, ccw):
        """E10：把 CIRCLE 边按圆弧采样，避免圆柱/圆角面只剩一条弦甚至退化。"""
        ox, oy, oz = matrix[0][3], matrix[1][3], matrix[2][3]
        ax = (matrix[0][0], matrix[1][0], matrix[2][0])
        ay = (matrix[0][1], matrix[1][1], matrix[2][1])

        def angle(p):
            dx, dy, dz = p[0] - ox, p[1] - oy, p[2] - oz
            return math.atan2(dx * ay[0] + dy * ay[1] + dz * ay[2],
                              dx * ax[0] + dy * ax[1] + dz * ax[2])

        a0 = angle(p1)
        a1 = angle(p2)
        if math.dist(p1, p2) < 1e-6:
            sweep = 2.0 * math.pi if ccw else -2.0 * math.pi
        elif ccw:
            sweep = (a1 - a0) % (2.0 * math.pi)
        else:
            sweep = -((a0 - a1) % (2.0 * math.pi))
        steps = max(6, int(abs(sweep) / (2.0 * math.pi) * 64.0) + 1)
        out = []
        for i in range(steps + 1):
            t = a0 + sweep * i / steps
            out.append((ox + radius * (math.cos(t) * ax[0] + math.sin(t) * ay[0]),
                        oy + radius * (math.cos(t) * ax[1] + math.sin(t) * ay[1]),
                        oz + radius * (math.cos(t) * ax[2] + math.sin(t) * ay[2])))
        out[0], out[-1] = p1, p2
        return out

    def edge_points(edge_id):
        edge = edges.get(edge_id)
        if edge is None:
            return []
        v1, v2, same_sense = edge[0], edge[1], edge[2]
        curve_ref = edge[3] if len(edge) > 3 else None
        p1 = vertices.get(v1)
        p2 = vertices.get(v2)
        if p1 is None or p2 is None:
            return []
        circle = circles.get(curve_ref)
        if circle is not None and circle[1] > 1e-9:
            matrix = placements.get(circle[0])
            if matrix is not None:
                # 边的走向始终是 v1 → v2；same_sense 只决定圆弧参数方向
                return arc_points(matrix, circle[1], p1, p2, same_sense)
        return [p1, p2]

    def loop_points(loop_id):
        entry = entities.get(loop_id)
        if entry is not None and entry["kind"] == "POLY_LOOP":
            out = []
            for pid in _refs(entry["args"]):
                pt = points.get(pid)
                if pt is None:
                    continue
                if not out or max(abs(pt[i] - out[-1][i])
                                  for i in range(3)) > MERGE_TOL:
                    out.append(pt)
            return out
        out = []
        segs = []
        for oid in loops.get(loop_id) or []:
            entry = entities.get(oid)
            if entry is None:
                continue
            if entry["kind"] == "ORIENTED_EDGE":
                refs = _refs(entry["args"])
                if not refs:
                    continue
                pts = edge_points(refs[-1])
                if not _bool_true(entry["args"].rsplit(",", 1)[-1]):
                    pts = list(reversed(pts))
            elif entry["kind"] == "EDGE_CURVE":
                pts = edge_points(oid)
            else:
                continue
            if len(pts) >= 2:
                segs.append(pts)
        # A3：先按端点重新串成环，再按顺序去重，避免乱序边把轮廓连成
        # 横穿零件的折线（三角化后就是一簇尖刺）。
        for pt in _stitch_segments(segs):
            if not out or max(abs(pt[i] - out[-1][i]) for i in range(3)) > MERGE_TOL:
                out.append(pt)
        if len(out) > 1 and max(abs(out[0][i] - out[-1][i])
                                for i in range(3)) <= MERGE_TOL:
            out.pop()
        return out

    def collect_ref_points(ref_id, out, depth=0):
        """递归兜底：某些文件把边环换成不常见的嵌套，直接沿引用收集顶点。"""
        if depth > 40 or len(out) > 4096:
            return
        entry = entities.get(ref_id)
        if entry is None:
            return
        kind = entry["kind"]
        if kind == "VERTEX_POINT":
            pt = vertices.get(ref_id)
            if pt is not None:
                out.append(pt)
        elif kind == "CARTESIAN_POINT":
            pt = points.get(ref_id)
            if pt is not None:
                out.append(pt)
        elif kind in ("ORIENTED_EDGE", "EDGE_CURVE", "EDGE_LOOP", "POLY_LOOP",
                      "FACE_OUTER_BOUND", "FACE_BOUND", "VERTEX_LOOP"):
            for nxt in _refs(entry["args"]):
                collect_ref_points(nxt, out, depth + 1)

    def face_polygon(fid):
        """返回 (外环, [内环...])。

        B1：ADVANCED_FACE 允许一个 FACE_OUTER_BOUND + 若干 FACE_BOUND（内孔。
        旧实现只取最外环，把内孔整个丢掉 —— 环形 / 带窗口的零件在二维与
        三维里都被“填平”，看起来就是多出来一块实心面。
        """
        bound_ids, _surface = face_entries[fid]
        outer_id = None
        hole_ids = []
        for bid in bound_ids:
            entry = entities.get(bid)
            if entry is not None and entry["kind"] == "FACE_OUTER_BOUND":
                outer_id = bounds.get(bid)
            elif bid in bounds and bounds[bid] is not None:
                hole_ids.append(bounds[bid])
        if outer_id is None and hole_ids:
            outer_id = hole_ids.pop(0)
        if outer_id is None:
            for bid in bound_ids:
                if bid in bounds:
                    outer_id = bounds[bid]
                    break
        poly = loop_points(outer_id) if outer_id is not None else []
        holes = []
        for lid in hole_ids:
            hp = loop_points(lid)
            if len(hp) >= 3:
                holes.append(hp)
        if len(poly) < 3:
            fallback = []
            for bid in bound_ids:
                collect_ref_points(bid, fallback)
            # 去重（按顺序）
            dedup = []
            for pt in fallback:
                if not dedup or max(abs(pt[i] - dedup[-1][i])
                                    for i in range(3)) > MERGE_TOL:
                    dedup.append(pt)
            poly = dedup
        return poly, holes

    out = []
    faces_seen = 0
    for fid in face_entries:
        if exterior_only and fid in void_faces and fid not in outer_faces:
            continue
        faces_seen += 1
        poly, holes = face_polygon(fid)
        if len(poly) < 3:
            continue
        sid = face_solid.get(fid)
        # 同一实体可能被多次实例化（同一子装配插入多个位置）：
        # 收集它所在表示的全部实例矩阵，逐个输出，避免所有实例叠在第一个位置。
        mats = []
        if sid is not None:
            for rep, items in reps.items():
                if sid in items:
                    mats.extend(matrices_for(rep))
        if not mats:
            mats = [_identity()]

        normal_dir = None
        _bound_ids, surface_id = face_entries[fid]
        surf = entities.get(surface_id)
        if surf is not None and surf["kind"] == "PLANE":
            sub_refs = _refs(surf["args"])
            if sub_refs:
                axis = entities.get(sub_refs[0])
                if axis is not None and axis["kind"] == "AXIS2_PLACEMENT_3D":
                    arefs = _refs(axis["args"])
                    if len(arefs) >= 2:
                        n = directions.get(arefs[1])
                        if n is not None:
                            normal_dir = n

        for matrix in mats:
            world = [tuple(value * scale for value in _mat_apply(matrix, p)) for p in poly]
            world_holes = [
                [tuple(value * scale for value in _mat_apply(matrix, q)) for q in hole]
                for hole in holes]
            normal = _norm(_mat_vec(matrix, normal_dir)) if normal_dir is not None \
                else _newell(world)
            out.append({"poly": world, "normal": normal, "holes": world_holes,
                        "id": fid, "solid": sid,
                        "surface": surf["kind"] if surf is not None else ""})
            if not exterior_only and len(out) >= MAX_MESH_FACES * 4:
                break
        if not exterior_only and len(out) >= MAX_MESH_FACES * 4:
            break

    if not out:
        # 兜底：没有可闭合的面时，用所有边环轮廓当开放折线，至少能投影
        for loop_id in loops:
            poly = loop_points(loop_id)
            if len(poly) >= 3:
                world = [_mat_apply(_identity(), (p[0] * scale, p[1] * scale,
                                                  p[2] * scale)) for p in poly]
                out.append({"poly": world, "normal": _newell(world)})
            if not exterior_only and len(out) >= MAX_MESH_FACES * 4:
                break
    if not out:
        raise ValueError(
            "未在文件中找到可用实体面：识别到 {e} 个实体、{p} 个点、{v} 个顶点、"
            "{d} 条边、{f} 个面、{s} 个壳。该文件可能只含 B_SPLINE 曲面且缺少"
            "边环，或使用了未支持的装配结构。".format(
                e=len(entities), p=len(points), v=len(vertices),
                d=len(edges), f=faces_seen, s=len(shells)))
    return out


# ========================================================================
# 投影 / 网格
# ========================================================================
def face_basis(install_normal, bottom_normal=None, up_hint=None):
    """由“安装面法线 + 底面法线”构造严格正交归一的投影基 (u, v, w)。

    - w：安装面外法线（投影方向）；
    - v：底面法线在 ⊥w 平面内的投影（二维图的“上”），朝向用 up_hint 校正；
    - u = v × w，随后重新正交化 v = w × u，三轴单位正交、右手系。
    C4：两面互相垂直时，二维图严格水平 / 垂直，不再出现轻微倾斜。
    """
    w = _norm(install_normal)
    v = None
    if bottom_normal is not None:
        bn = _norm(bottom_normal)
        if up_hint is not None and _dot(bn, up_hint) < 0.0:
            bn = tuple(-c for c in bn)
        cand = _sub(bn, tuple(c * _dot(bn, w) for c in w))
        if math.sqrt(_dot(cand, cand)) > 1e-6:
            v = cand
    if v is None and up_hint is not None:
        cand = _sub(up_hint, tuple(c * _dot(up_hint, w) for c in w))
        if math.sqrt(_dot(cand, cand)) > 1e-6:
            v = cand
    if v is None:
        return basis_from_normal(w)
    v = _norm(v)
    u = _norm(_cross(v, w))
    v = _norm(_cross(w, u))
    u = _norm(_cross(v, w))
    return (u, v, w)


def _point_in_poly(x, y, poly):
    """二维点在多边形内（射线法，奇偶规则）。poly 为 [(u, v), ...]。"""
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i][0], poly[i][1]
        xj, yj = poly[j][0], poly[j][1]
        if (yi > y) != (yj > y):
            xcross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < xcross:
                inside = not inside
        j = i
    return inside


def _scan_spans(poly, holes, cell, minu, minv, gw, gh):
    """B1：扫描线把（带孔洞的）多边形转成整行格子区间 [(gy, gx0, gx1)]。

    以前用“质心 + 顶点 75% 处”四个采样点判断遮挡，面积一大、形状一凹就会
    误判：该被挡住的面留下、孔洞也被当成实心，于是投影里冒出多余轮廓。
    改成按格子逐个判断，等价于像素级深度测试。
    """
    rings = [poly] + [h for h in (holes or []) if len(h) >= 3]
    pts = [p for ring in rings for p in ring]
    if not pts:
        return []
    ys = [p[1] for p in pts]
    gy0 = max(0, int(math.floor((min(ys) - minv) / cell)))
    gy1 = min(gh - 1, int(math.floor((max(ys) - minv) / cell)))
    out = []
    for gy in range(gy0, gy1 + 1):
        yy = minv + (gy + 0.5) * cell
        xs = []
        for ring in rings:
            m = len(ring)
            for i in range(m):
                a = ring[i]
                b = ring[(i + 1) % m]
                if (a[1] > yy) != (b[1] > yy):
                    xs.append(a[0] + (yy - a[1]) * (b[0] - a[0]) / (b[1] - a[1]))
        if len(xs) < 2:
            continue
        xs.sort()
        for k in range(0, len(xs) - 1, 2):
            gx0 = max(0, int(math.ceil((xs[k] - minu) / cell)))
            gx1 = min(gw - 1, int(math.floor((xs[k + 1] - minu) / cell)) - 1)
            if gx1 >= gx0:
                out.append((gy, gx0, gx1))
    return out


def face_area(face):
    """面的平面面积（Newell 面积，mm²）。

    A5：闭合薄管（CYLINDRICAL_SURFACE 等）的边界环沿管子绕一整圈，
    Newell 面积≈0——这种面在平面投影里没有面积，无法代表一个安装平面。
    """
    poly = (face or {}).get("poly") or []
    if len(poly) < 3:
        return 0.0
    nx = ny = nz = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0, z0 = poly[i]
        x1, y1, z1 = poly[(i + 1) % n]
        nx += (y0 - y1) * (z0 + z1)
        ny += (z0 - z1) * (x0 + x1)
        nz += (x0 - x1) * (y0 + y1)
    return 0.5 * math.sqrt(nx * nx + ny * ny + nz * nz)


# A5：可作为安装面 / 底面的最小平面面积（mm²）与最小二维投影面积（mm²）
MIN_FACE_AREA = 0.5
MIN_PROJ_AREA = 0.05


def face_is_plane(face):
    """面是否是平面（只有平面才能定义安装面 / 底面的法线与深度）。"""
    kind = str((face or {}).get("surface") or "").upper()
    return kind in ("", "PLANE")


def face_usable(face):
    """A5：该面能否作为安装面 / 底面。

    - 必须是平面（曲面没有唯一的法线，投影会歪）；
    - 平面面积必须 ≥ MIN_FACE_AREA（排除退化面 / 薄管 / 细长尖刺面）。
    """
    return face_is_plane(face) and face_area(face) >= MIN_FACE_AREA


def part_face_mask(faces):
    """保留模型中所有具有有效边界的实体面，包括外壳、盖板和分离安装件。"""
    return [len(face.get("poly") or []) >= 3 for face in faces]


def attached_faces(faces):
    """提取具有可绘制边界的模型面。"""
    mask = part_face_mask(faces)
    out = [f for f, ok in zip(faces, mask) if ok]
    return out or faces


def project_faces(faces, basis=None, hidden=True, w_origin=None):
    """按给定正交基投影：返回二维多边形与包围盒。

    hidden=True 时做隐藏线剔除：
    - 背面剔除：法线背向观察者的面直接丢弃；
    - 遮挡剔除：整个面都被更靠近观察者的面盖住时丢弃该面。
    包围盒仍按全部面计算，保证投影尺寸 / 深度不受剔除影响。

    w_origin：安装面所在的深度（w 值）。给定后深度从该平面算起，
    安装面背后的几何（例如零件背面凸出的细弹簧丝）不再把深度撑大，
    也不会被当成“安装面贴板”的锚点。
    """
    u, v, w = basis or basis_from_normal(faces[0]["normal"])
    # A5：先剔除与本体分离的构造实体（卡簧钢丝等），
    # 二维轮廓和包围盒都只按真实属于本零件的实体计算。
    faces = attached_faces(faces)
    all_polys = []
    entries = []
    for face in faces:
        pts = [(_dot(p, u), _dot(p, v), _dot(p, w)) for p in face["poly"]]
        if len(pts) < 3:
            continue
        all_polys.append(pts)
        # A5：投影后面积≈0 的面（闭合薄管 / 自重叠环）在二维里只会画成
        # 一条发丝线（截图里“突出的细线”），不进入二维轮廓。
        if abs(_poly_area2([(p[0], p[1]) for p in pts])) < MIN_PROJ_AREA:
            continue
        holes = [[(_dot(p, u), _dot(p, v), _dot(p, w)) for p in hole]
                 for hole in (face.get("holes") or []) if len(hole) >= 3]
        normal = face.get("normal")
        facing = _dot(normal, w) if normal is not None else 1.0
        depth = sum(p[2] for p in pts) / len(pts)
        entries.append((pts, holes, facing, depth))
    if not all_polys:
        raise ValueError("投影后没有可用轮廓。")
    if not entries:
        # 全部面在投影方向上都退化：退回全部轮廓，保证仍有几何可画
        entries = [(poly, [], 1.0, sum(p[2] for p in poly) / len(poly))
                   for poly in all_polys]

    xs = [p[0] for poly in all_polys for p in poly]
    ys = [p[1] for poly in all_polys for p in poly]
    zs = [p[2] for poly in all_polys for p in poly]
    zmin = min(zs)
    if w_origin is not None:
        zmin = min(float(w_origin), max(zs))
    bbox = (min(xs), min(ys), max(xs), max(ys), zmin, max(zs))

    if not hidden or len(entries) < 3:
        return {"polys": [pts for pts, _h, _f, _d in entries],
                "holes": [h for _p, h, _f, _d in entries],
                "bbox": bbox, "basis": (u, v, w)}

    # 法线朝向可能整体内翻（部分 CAD 导出）：按多数面修正判断方向。
    pos = sum(1 for _pts, _h, facing, _d in entries if facing > 0.0)
    neg = sum(1 for _pts, _h, facing, _d in entries if facing < 0.0)
    sign = 1.0 if pos >= neg else -1.0
    front = [(pts, holes, depth) for pts, holes, facing, depth in entries
             if sign * facing >= -1e-9]
    if not front:
        front = [(pts, holes, depth) for pts, holes, _facing, depth in entries]

    # 近 → 远排序后逐面做“格子级”深度测试：整面的所有格子都被更近的面
    # 覆盖才丢弃，避免把半截可见的面也删掉，也避免被遮挡的内腔留下轮廓。
    minu, minv = bbox[0], bbox[1]
    cell = 1.0
    gw = max(24, int(math.ceil((bbox[2] - minu) / cell)) + 2)
    gh = max(24, int(math.ceil((bbox[3] - minv) / cell)) + 2)
    mask = bytearray(gw * gh)
    front.sort(key=lambda it: it[2], reverse=True)
    kept = []
    kept_holes = []
    for pts, holes, _depth in front:
        poly2d = [(p[0], p[1]) for p in pts]
        holes2d = [[(p[0], p[1]) for p in hole] for hole in holes]
        spans = _scan_spans(poly2d, holes2d, cell, minu, minv, gw, gh)
        if not spans:
            continue
        visible = False
        for gy, gx0, gx1 in spans:
            row = gy * gw
            for gx in range(gx0, gx1 + 1):
                if not mask[row + gx]:
                    visible = True
                    break
            if visible:
                break
        if visible:
            kept.append(pts)
            kept_holes.append(holes)
            for gy, gx0, gx1 in spans:
                row = gy * gw
                for gx in range(gx0, gx1 + 1):
                    mask[row + gx] = 1
    if not kept:
        kept = [pts for pts, _h, _d in front]
        kept_holes = [h for _p, h, _d in front]
    return {"polys": kept, "holes": kept_holes, "bbox": bbox, "basis": (u, v, w)}


def projection_size(projection):
    minu, minv, maxu, maxv, minw, maxw = projection["bbox"]
    return (maxu - minu, maxv - minv, maxw - minw)


def _poly_area2(loop):
    s = 0.0
    n = len(loop)
    for i in range(n):
        x1, y1 = loop[i]
        x2, y2 = loop[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _tri_2d(loop):
    """简单（可凹）多边形耳切三角化，返回顶点索引三元组。"""
    n = len(loop)
    if n < 3:
        return []
    if n == 3:
        return [(0, 1, 2)]
    idx = list(range(n)) if _poly_area2(loop) >= 0 else list(range(n - 1, -1, -1))

    def cross(o, a, b):
        return ((loop[a][0] - loop[o][0]) * (loop[b][1] - loop[o][1])
                - (loop[a][1] - loop[o][1]) * (loop[b][0] - loop[o][0]))

    out = []
    guard = 0
    while len(idx) > 3 and guard < 4 * n:
        guard += 1
        found = False
        m = len(idx)
        for k in range(m):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % m]
            if cross(i0, i1, i2) <= 1e-12:
                continue
            inside = False
            for j in idx:
                if j in (i0, i1, i2):
                    continue
                if (cross(i0, i1, j) >= 0 and cross(i1, i2, j) >= 0
                        and cross(i2, i0, j) >= 0):
                    inside = True
                    break
            if inside:
                continue
            out.append((i0, i1, i2))
            idx.pop(k)
            found = True
            break
        if not found:
            break
    if len(idx) == 3:
        out.append(tuple(idx))
    elif len(idx) > 3:
        out.extend((idx[0], idx[k], idx[k + 1]) for k in range(1, len(idx) - 1))
    return out


def _silhouette_loops(projection):
    """B1：把可见面片精确求并集，取外轮廓 + 内孔（相对包围盒左下角，mm）。

    用 QPainterPath.united() 做布尔并集（与填充规则、顶点绕向无关），
    不会再像栅格化那样把圆孔切成台阶。返回 [外环, 内孔...]。
    """
    minu, minv = projection["bbox"][0], projection["bbox"][1]
    try:
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QPainterPath, QPolygonF
    except ImportError:     # 无 Qt 环境：退回空（调用方用面片兜底）
        return []
    parts = []
    for poly in projection["polys"]:
        part = QPainterPath()
        part.addPolygon(QPolygonF([QPointF(p[0] - minu, p[1] - minv)
                                   for p in poly]))
        parts.append(part)
    # 成对求并集，避免按导入顺序反复重建越来越大的轮廓。
    while len(parts) > 1:
        parts = [parts[i].united(parts[i+1]) if i+1 < len(parts) else parts[i]
                 for i in range(0, len(parts), 2)]
    union = parts[0] if parts else QPainterPath()
    loops = []
    for sub in union.toSubpathPolygons():
        pts = [(p.x(), p.y()) for p in sub]
        if len(pts) > 1 and math.dist(pts[0], pts[-1]) < 1e-9:
            pts.pop()
        if len(pts) >= 3 and abs(_poly_area2(pts)) > 1e-8:
            loops.append(pts)
    loops.sort(key=lambda l: abs(_poly_area2(l)), reverse=True)
    return loops


def projection_silhouette(projection):
    """只取当前正交投影的外边界，消除内部面边、三角边和嵌套内环。"""
    loops = _silhouette_loops(projection)
    outer = []
    for loop in loops:
        if any(_point_in_poly(loop[0][0], loop[0][1], parent) for parent in outer):
            continue
        outer.append(loop)
    if not outer:
        raise ValueError("无法提取该视图的外轮廓。")
    return outer


def mesh_from_projection(projection):
    """投影结果 → 供三维使用的网格（顶点相对包围盒左下角）。

    B1：旧实现把“所有保留面”按各自深度原样塞进网格，三维里就是一堆互相
    穿插的浮空薄片（截图里那块多余的几何）。这里改成实体化：
    - 最前一层（可见层）的面做正面细节；
    - 外轮廓 + 内孔挤出成侧壁与背面，保证是一块闭合体，不再有多余浮片。
    """
    minu, minv, _maxu, _maxv, minw, maxw = projection["bbox"]
    width, height, depth = projection_size(projection)
    index = {}
    verts = []
    faces = []

    def vid(uv, depth_val):
        key = (round(float(uv[0]), 3), round(float(uv[1]), 3),
               round(float(depth_val) - minw, 3))
        i = index.get(key)
        if i is None:
            i = len(verts)
            index[key] = i
            verts.append([key[0], key[1], key[2]])
        return i

    loops = _silhouette_loops(projection)
    if not loops:
        # 取不到轮廓（无 Qt / 退化）：退回只放可见层，至少不再是多层浮片
        for poly in projection["polys"][:MAX_MESH_FACES]:
            uv = [(p[0] - minu, p[1] - minv) for p in poly]
            for a, b, c in _tri_2d(uv):
                faces.append([vid(uv[a], poly[a][2]), vid(uv[b], poly[b][2]),
                              vid(uv[c], poly[c][2])])
        if not faces:
            pts = [(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)]
            faces = [[vid(pts[0], maxw), vid(pts[1], maxw),
                      vid(pts[2], maxw), vid(pts[3], maxw)]]
    outer = loops[0] if loops else []
    for li, loop in enumerate(loops):
        top = [vid(pt, maxw) for pt in loop]
        bot = [vid(pt, minw) for pt in loop]
        # 外环与“落在外环之外的孤岛”前后封口；外环内部的环是通孔，不封口。
        if li == 0 or not _point_in_poly(loop[0][0], loop[0][1], outer):
            for a, b, c in _tri_2d(loop):
                faces.append([top[a], top[b], top[c]])
                faces.append([bot[a], bot[b], bot[c]])
        m = len(loop)
        for i in range(m):
            j = (i + 1) % m
            faces.append([top[i], top[j], bot[j], bot[i]])

    if len(verts) > MAX_POINTS:
        verts, faces = verts[:MAX_POINTS], [f for f in faces
                                            if max(f) < MAX_POINTS]
    return {"verts": verts, "faces": faces,
            "size": [round(width, 3), round(height, 3), round(depth, 3)]}


def _cluster_tris(tris, cell):
    """顶点聚类：按 cell 网格合并靠近的顶点，去掉退化 / 重复三角形。

    B2：只合并“同一个顶点在不同面里出现多次”的重复点，保留文件里的
    真实坐标（取该格内第一个顶点），不把坐标吸到网格角点——否则细小的
    台阶、卡脚会被拉平，看起来像换了一个零件。
    """
    verts = []
    index = {}
    seen = set()
    out = []

    def vid(p):
        if cell is None:
            key = tuple(round(value, 6) for value in p)
        else:
            key = tuple(math.floor(value / cell) for value in p)
        i = index.get(key)
        if i is None:
            i = len(verts)
            index[key] = i
            verts.append((p[0], p[1], p[2]))
        return i

    for tri in tris:
        a, b, c = (vid(p) for p in tri)
        if a == b or b == c or a == c:
            continue
        # B2：丢掉退化三角形（共线 / 面积极小）。它们的法线算出来是 0，
        # 受光后变成暗色细条，正是三维里那些“条纹乱面”。
        pa, pb, pc = verts[a], verts[b], verts[c]
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        if math.sqrt(_dot(cr, cr)) * 0.5 < 1e-8:
            continue
        key = tuple(sorted((a, b, c)))
        if key in seen:
            continue
        seen.add(key)
        out.append([a, b, c])
    return verts, out


def _simplify_loop(pts3, eps=0.05, max_pts=400):
    """B2：只删“重复点 / 共线点”，不移动任何顶点，外形不变。

    导入的 STP 边界常常把一条直线拆成上百个 0.01mm 的小段（这份固定
    端子前后大面各有 999 个点），直接耳切会产生大量细长三角，受光后
    出现条纹状乱面。这里按 eps 去掉共线冗余点，保留所有真实拐点。
    """
    if len(pts3) < 4:
        return list(pts3)
    out = []
    for p in pts3:
        if not out or max(abs(p[i] - out[-1][i]) for i in range(3)) > 1e-4:
            out.append(p)
    if len(out) > 3 and max(abs(out[0][i] - out[-1][i]) for i in range(3)) <= 1e-4:
        out.pop()
    changed = True
    while changed and len(out) > 3:
        changed = False
        keep = []
        n = len(out)
        for i in range(n):
            a, b, c = out[i - 1], out[i], out[(i + 1) % n]
            ab = _sub(b, a)
            ac = _sub(c, a)
            cross = _cross(ab, ac)
            area = math.sqrt(_dot(cross, cross))
            length = math.sqrt(_dot(ac, ac))
            if length > 1e-9 and area / length <= eps:
                changed = True
                continue
            keep.append(b)
        if len(keep) < 3:
            break
        out = keep
    if len(out) > max_pts:
        out = _rdp_closed(out, eps * 2.0)
    return out


def _rdp_closed(pts, eps):
    """闭合环的 Douglas-Peucker：从离首点最远的点切成两段分别抽稀。"""
    n = len(pts)
    if n < 3:
        return list(pts)
    far = max(range(n), key=lambda i: math.dist(pts[i], pts[0]))
    a = _rdp(pts[:far + 1], eps)
    b = _rdp(pts[far:] + [pts[0]], eps)
    return a[:-1] + b[:-1]


def _rdp(pts, eps):
    if len(pts) < 3:
        return list(pts)
    a, b = pts[0], pts[-1]
    ab = _sub(b, a)
    denom = _dot(ab, ab)
    best, bi = 0.0, 0
    for i in range(1, len(pts) - 1):
        p = pts[i]
        if denom < 1e-12:
            d = math.dist(p, a)
        else:
            t = max(0.0, min(1.0, _dot(_sub(p, a), ab) / denom))
            q = tuple(a[axis] + ab[axis] * t for axis in range(3))
            d = math.dist(p, q)
        if d > best:
            best, bi = d, i
    if best <= eps:
        return [pts[0], pts[-1]]
    return _rdp(pts[:bi + 1], eps)[:-1] + _rdp(pts[bi:], eps)


def _strip_triangles(pts3):
    """A5：把「闭合薄管 / 自重叠环」的边界配成梯形条带（正确的曲面近似）。

    #1280 这类 CYLINDRICAL_SURFACE 的边界环是「两个端部圆弧 + 两条长接缝」，
    平面耳切会把整根管子压成一片零面积膜，切出 23mm 长、0.1mm 宽的尖刺
    （三维里就是那条“突出的细线”）。这里沿最长轴把环上的点分成两簇
    （管子两端），各自按绕轴角度排序后逐点配成四边形，得到真实管面，
    且不会产生细长尖刺。

    两簇点数不一致 / 形状不匹配时返回 []，由调用方退回原耳切逻辑。
    """
    n = len(pts3)
    if n < 6:
        return []
    step = max(1, n // 24)
    best = (0.0, 0, 0)
    for i in range(0, n, step):
        for j in range(0, n, step):
            d = math.dist(pts3[i], pts3[j])
            if d > best[0]:
                best = (d, i, j)
    if best[0] < 1.0:
        return []
    axis = _norm(_sub(pts3[best[2]], pts3[best[1]]))
    cx = sum(p[0] for p in pts3) / n
    cy = sum(p[1] for p in pts3) / n
    cz = sum(p[2] for p in pts3) / n
    ts = [_dot(_sub(p, (cx, cy, cz)), axis) for p in pts3]
    mid = sorted(ts)[n // 2]
    ga = [i for i in range(n) if ts[i] <= mid]
    gb = [i for i in range(n) if ts[i] > mid]
    if len(ga) < 3 or len(gb) < 3 or abs(len(ga) - len(gb)) > 2:
        return []
    e1 = _cross(axis, (0.0, 0.0, 1.0))
    if math.sqrt(_dot(e1, e1)) < 0.2:
        e1 = _cross(axis, (1.0, 0.0, 0.0))
    e1 = _norm(e1)
    e2 = _cross(axis, e1)

    def ring(ids):
        mx = sum(pts3[i][0] for i in ids) / len(ids)
        my = sum(pts3[i][1] for i in ids) / len(ids)
        mz = sum(pts3[i][2] for i in ids) / len(ids)
        pair = []
        for i in ids:
            d = _sub(pts3[i], (mx, my, mz))
            pair.append((math.atan2(_dot(d, e2), _dot(d, e1)), i))
        pair.sort()
        return pair

    ra, rb = ring(ga), ring(gb)
    m = min(len(ra), len(rb))
    if m < 3:
        return []
    ra, rb = ra[:m], rb[:m]
    # 两簇的角度序列可能错位或反向：枚举循环位移 + 正反向，取角度差最小者
    best_shift, best_rev, best_cost = 0, False, None
    for rev in (False, True):
        b = list(reversed(rb)) if rev else list(rb)
        for k in range(m):
            cost = 0.0
            for i in range(m):
                da = abs(ra[i][0] - b[(i + k) % m][0])
                cost += min(da, 2.0 * math.pi - da)
            if best_cost is None or cost < best_cost:
                best_shift, best_rev, best_cost = k, rev, cost
    b = list(reversed(rb)) if best_rev else list(rb)
    b = [b[(i + best_shift) % m][1] for i in range(m)]
    a = [i for _ang, i in ra]
    tris = []
    for i in range(m):
        j = (i + 1) % m
        a0, a1 = pts3[a[i]], pts3[a[j]]
        b0, b1 = pts3[b[i]], pts3[b[j]]
        tris.append((a0, a1, b0))
        tris.append((a1, b1, b0))
    return tris


def _face_tris(pts3, normal, *, holes=(), detail=False):
    """单个 STP 面的三角化：统一在面内最佳投影上耳切，顶点全部来自文件。

    B2：之前对“非平面”面改用「重心 + 逐边扇」，重心往往落在零件内部，
    扇形三角形会从面中心发散出去，三维里就是图 2 那种放射状乱面。
    这里对所有面都用边界点耳切，不引入任何新顶点；耳切失败时退回首点
    扇形（仍只在边界环上连线），保证外形与原文件一致。

    A5：闭合薄管（边界环在平面投影里自重叠，面积≈0）耳切只能切出细长
    尖刺，改用 `_strip_triangles` 按管面配成条带。
    """
    n = normal or _newell(pts3)
    if math.sqrt(_dot(n, n)) < 1e-9:
        n = _newell(pts3)
    if math.sqrt(_dot(n, n)) < 1e-9:
        n = _cross(_sub(pts3[1], pts3[0]), _sub(pts3[2], pts3[0]))
    pts3 = _simplify_loop(pts3, eps=0.0001 if detail else 0.002)
    if len(pts3) < 3:
        return []
    ex = _sub(pts3[1], pts3[0])
    if math.sqrt(_dot(ex, ex)) < 1e-9:
        ex = _sub(pts3[2], pts3[0])
    eye = _cross(n, ex)
    if math.sqrt(_dot(ex, ex)) < 1e-9 or math.sqrt(_dot(eye, eye)) < 1e-9:
        ex, eye = basis_from_normal(n)[:2]
    ex = _norm(ex)
    eye = _norm(eye)
    base = pts3[0]
    loop2 = [(_dot(_sub(p, base), ex), _dot(_sub(p, base), eye)) for p in pts3]
    if holes:
        from ezdxf.math.triangulation import mapbox_earcut_2d

        boundary = dict(zip(loop2, pts3))
        hole_loops = []
        for hole in holes:
            loop = [(_dot(_sub(p, base), ex), _dot(_sub(p, base), eye)) for p in hole]
            boundary.update(zip(loop, hole))
            hole_loops.append(loop)
        return _drop_degenerate([
            tuple(boundary[(p.x, p.y)] for p in triangle)
            for triangle in mapbox_earcut_2d(loop2, hole_loops)
        ])
    if _loop_is_slit(loop2):
        strip = _strip_triangles(pts3)
        if strip:
            return _drop_degenerate(strip)
    tris = _tri_2d(loop2)
    if tris:
        return _drop_degenerate([(pts3[a], pts3[b], pts3[c])
                                 for a, b, c in tris])
    return _drop_degenerate([(pts3[0], pts3[i], pts3[i + 1])
                             for i in range(1, len(pts3) - 1)])


def _drop_degenerate(tris):
    """去掉三点共线的零面积三角形。

    耳切遇到共线顶点会切出 0 面积的“耳朵”（例如 36.8mm 长、面积 0 的条），
    三维里虽然不可见，但同色描边会顺着它画出一条发丝线；直接丢掉。
    """
    out = []
    for a, b, c in tris:
        n = _cross(_sub(b, a), _sub(c, a))
        if 0.5 * math.sqrt(_dot(n, n)) > 1e-6:
            out.append((a, b, c))
    return out


def _loop_is_slit(loop2):
    """A5：判断平面投影里的环是否“自重叠 / 闭合薄管”。

    有向面积远小于「每一段相对重心的三角形面积之和」时，说明环在投影里
    来回穿越（薄管绕一圈、自交多边形），耳切必然切出细长尖刺。
    """
    n = len(loop2)
    if n < 6:
        return False
    cx = sum(p[0] for p in loop2) / n
    cy = sum(p[1] for p in loop2) / n
    acc = 0.0
    for i in range(n):
        x1, y1 = loop2[i][0] - cx, loop2[i][1] - cy
        x2, y2 = loop2[(i + 1) % n][0] - cx, loop2[(i + 1) % n][1] - cy
        acc += abs(x1 * y2 - x2 * y1)
    abs_area = 0.5 * acc
    if abs_area < 1e-9:
        return False
    return abs(_poly_area2(loop2)) < 0.2 * abs_area


def mesh_from_faces(faces, basis=None, max_faces=MAX_MESH_FACES, w_install=None,
                    max_cell=3.0, exterior_faces=False, face_roles=None):
    """STP 实体面 → 真实三维网格（B2：导入 STP 直接使用文件里的几何）。

    与 mesh_from_projection 的区别：不做投影 / 挤出，每个 ADVANCED_FACE
    按自身平面三角化后原样保留，所以三维里看到的就是 STP 的真实外形
    （侧壁、台阶、安装脚都在），不会再退化成“投影轮廓拉出来的方块”。

    - 顶点输出到 (u, v, w) 局部坐标，原点在包围盒最小角，单位 mm；
    - w_install：安装面所在的 w（原始坐标）。写入 mesh["w_install"]
      （相对包围盒最小角的偏移），布局页据此把安装面贴在安装板上，
      而安装面背后的几何（如图 1 那条凸出的细弹簧丝）落到板内侧，
      不再把整件零件顶出 63mm；
    - max_faces=None 时只合并重合顶点，保留边界细节。
    """
    u, v, w = basis or basis_from_normal(faces[0]["normal"])
    # A5：与 project_faces 一致，先剔除分离的构造实体，
    # 三维网格里不再出现那条 63mm 长的卡簧钢丝尖刺。
    faces = attached_faces(faces)
    raw = []
    outlines = []

    def transform(loop):
        return [(_dot(p, u), _dot(p, v), _dot(p, w)) for p in loop]

    for face in faces:
        poly3 = face.get("poly") or []
        if len(poly3) < 3:
            continue
        pts3 = transform(poly3)
        holes = [transform(hole) for hole in face.get("holes", ())]
        plane = face_is_plane(face)
        nw = face.get("normal") or _newell(poly3)
        # 法线必须换到同一个 (u, v, w) 坐标系里，否则耳切用的投影轴与
        # 顶点坐标系不一致，会把面切成自重叠的长条。
        n = (_dot(nw, u), _dot(nw, v), _dot(nw, w))
        if exterior_faces:
            outlines.append((pts3, holes, n, plane, (face_roles or {}).get(id(face), "")))
        raw.extend(_face_tris(pts3, n, holes=holes, detail=max_faces is None))
    if not raw:
        raise ValueError("该 STP 没有可用的三维面片。")

    cell = None if max_faces is None else min(0.05, max_cell)
    while True:
        verts, tris = _cluster_tris(raw, cell)
        if cell is None or len(tris) <= max_faces or cell >= max_cell:
            break
        cell = min(max_cell, cell * 1.5)
    if not verts or not tris:
        raise ValueError("该 STP 的三维网格为空。")

    minu = min(p[0] for p in verts)
    minv = min(p[1] for p in verts)
    minw = min(p[2] for p in verts)
    precision = 6 if max_faces is None else 3
    def local(p, decimals=precision):
        return [round(p[0] - minu, decimals), round(p[1] - minv, decimals),
                round(p[2] - minw, decimals)]

    out_verts = [local(p) for p in verts]
    # B2：坐标四舍五入到 0.001mm 后，个别极小的三角形会被压成退化面，
    # 法线为 0 画出来是暗色细条，这里再按最终坐标过滤一次。
    kept = []
    for tri in tris:
        pa, pb, pc = (out_verts[i] for i in tri)
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        if math.sqrt(_dot(cr, cr)) * 0.5 < 1e-8:
            continue
        kept.append(tri)
    tris = kept
    if not tris:
        raise ValueError("该 STP 的三维网格为空。")
    maxu = max(p[0] for p in out_verts)
    maxv = max(p[1] for p in out_verts)
    maxw = max(p[2] for p in out_verts)
    wi = 0.0
    if w_install is not None:
        wi = max(0.0, min(maxw, round(float(w_install) - minw, precision)))
    mesh = {"verts": out_verts, "faces": tris,
            "size": [round(maxu, precision), round(maxv, precision), round(maxw, precision)],
            "w_install": wi, "cad_frame": ((u, v, w), (minu, minv, minw))}
    if outlines:
        mesh["exterior_faces"] = [
            {"outer": [local(p, 6) for p in outer],
             "holes": [[local(p, 6) for p in hole] for hole in holes],
             "normal": [round(value, 8) for value in normal], "plane": plane,
             "role": role}
            for outer, holes, normal, plane, role in outlines
        ]
    return mesh


def dumps_mesh(mesh):
    return json.dumps(mesh, separators=(",", ":"))


def reduce_mesh(mesh, max_faces):
    """按目标三角面数聚类减面，保留 STP 的真实外形与深度台阶。"""
    if not mesh:
        return None
    faces = mesh.get("faces") or []
    verts = mesh.get("verts") or []
    if max_faces <= 0 or len(faces) <= max_faces:
        return mesh
    import numpy as np

    # 只处理副本。按顶点归格，避免每次尝试都用 Python 遍历所有三角形。
    points = np.asarray(verts, dtype=np.float64)
    if any(len(face) != 3 for face in faces):
        return mesh
    indices = np.asarray(faces, dtype=np.int64)
    if (points.ndim != 2 or points.shape[1] != 3 or indices.ndim != 2
            or indices.shape[1] != 3 or indices.min() < 0 or indices.max() >= len(points)
            or not np.isfinite(points).all()):
        return mesh
    local = points - points.min(axis=0)
    diagonal = float(np.linalg.norm(local.max(axis=0)))
    if diagonal <= 0:
        return mesh
    cell = diagonal * min(0.005, 0.1 / math.sqrt(max_faces))
    best = None
    for _ in range(16):
        # 短轴单独分层，避免薄件正背面合并；大场景使用更粗的预览层级。
        layers = min(8, max(2, int(math.sqrt(max_faces / 110))))
        pitch = np.clip(local.max(axis=0) / layers, cell / 32, cell)
        grid = np.floor(local / pitch).astype(np.int64)
        # 三个方向各自使用独立的整数位段。
        keys = (grid[:, 0] << 32) | (grid[:, 1] << 16) | grid[:, 2]
        _, representatives, remap = np.unique(keys, return_index=True, return_inverse=True)
        a, b, c = remap.reshape(-1)[indices].T
        valid = (a != b) & (b != c) & (a != c)
        if not valid.any():
            break
        tri = np.column_stack((a[valid], b[valid], c[valid]))
        if len(tri) <= max(10000, 4 * max_faces):
            ordered = np.sort(tri, axis=1)
            n = len(representatives)
            _, unique = np.unique((ordered[:, 0]*n + ordered[:, 1])*n + ordered[:, 2],
                                  return_index=True)
            tri = tri[unique]
        # 选择离格子中心最近的实际顶点，并优先保留极值点。
        center = (grid + 0.5) * pitch
        distance = np.sum((local - center)**2, axis=1)
        groups = remap.reshape(-1)
        nearest = np.full(len(representatives), np.inf)
        np.minimum.at(nearest, groups, distance)
        chosen = np.flatnonzero(distance == nearest[groups])
        representatives[groups[chosen]] = chosen
        extrema = np.r_[points.argmin(axis=0), points.argmax(axis=0)]
        representatives[groups[extrema]] = extrema
        best = points[representatives], tri
        if len(tri) <= max_faces or cell >= diagonal * 0.3:
            break
        cell *= min(1.8, max(1.08, (len(tri) / max_faces)**0.38))
    if best is None:
        return mesh
    vertices, triangles = best
    # 保留原始极值点，布局按顶点范围确定尺寸和安装面位置。
    from .visible_edges import installation_view_sign
    return {"verts": np.vstack((vertices, points[extrema])).tolist(),
            "preview_direction": mesh.get("preview_direction") or installation_view_sign(mesh, verts),
            "faces": triangles.tolist(), "size": mesh.get("size"),
            "w_install": mesh.get("w_install", 0.0)}


def _compact_boundaries(records, tolerance=0.04):
    """只简化图库 STEP 的共享边，保留分叉点、尖角和模型极值点。"""
    from collections import defaultdict

    neighbors = defaultdict(set)
    loops = []
    for face in records:
        for loop in (face["outer"], *face["holes"]):
            points = [tuple(p) for p in loop]
            loops.append(points)
            for i, p in enumerate(points):
                q = points[i-1]
                if q != p:
                    neighbors[p].add(q)
                    neighbors[q].add(p)
    keep = set()
    for p, linked in neighbors.items():
        if len(linked) != 2:
            keep.add(p)
            continue
        a, b = linked
        u, v = _sub(a, p), _sub(b, p)
        if _dot(u, v) > -0.94 * math.sqrt(_dot(u, u) * _dot(v, v)):
            keep.add(p)
    if neighbors:
        for axis in range(3):
            keep.add(min(neighbors, key=lambda p: p[axis]))
            keep.add(max(neighbors, key=lambda p: p[axis]))
    # 两相邻面共用同一组保留点，防止独立抽稀后接缝开裂。
    for pts in loops:
        if len(pts) <= 4:
            keep.update(pts)
            continue
        cuts = [i for i, p in enumerate(pts) if p in keep]
        if len(cuts) < 2:
            start = cuts[0] if cuts else 0
            reduced = _rdp_closed(pts[start:] + pts[:start], tolerance)
            keep.update(reduced if len(reduced) >= 3 else pts)
        else:
            cuts.append(cuts[0] + len(pts))
            for i, j in zip(cuts, cuts[1:]):
                if j > i + 1:
                    chain = pts[i:j+1] if j < len(pts) else pts[i:] + pts[:j-len(pts)+1]
                    keep.update(_rdp(chain, tolerance))
        if sum(p in keep for p in pts) < 3:
            keep.update(pts)
    def compact(loop):
        return [p for p in loop if tuple(p) in keep]
    return [dict(face, outer=compact(face["outer"]),
                 holes=[compact(loop) for loop in face["holes"]]) for face in records]


def _planar_pairs(triangles):
    """圆柱等条带相邻三角面共面时合成四边形，不改变边界。"""
    pending = None
    for tri in triangles:
        if pending is not None:
            shared = [p for p in pending if p in tri]
            if len(shared) == 2:
                a, b = shared
                u = next(p for p in pending if p not in shared)
                v = next(p for p in tri if p not in shared)
                n = _newell(pending)
                if (abs(_dot(_sub(v, a), n)) < 1e-6 and
                        _dot(_cross(_sub(b, a), _sub(u, a)),
                             _cross(_sub(b, a), _sub(v, a))) < 0):
                    quad = [u, a, v, b]
                    yield quad if _dot(_newell(quad), n) > 0 else quad[::-1]
                    pending = None
                    continue
            yield pending
        pending = tri
    if pending is not None:
        yield pending


def _write_mesh_step(mesh, *, simplified=True, tolerance=0.04):
    """把外部网格写成毫米制 STEP，内容固定以支持图库去重。"""
    vertices = mesh.get("verts") or []
    triangles = mesh.get("faces") or []
    if not vertices or not triangles:
        raise ValueError("模型外形为空，无法保存到图库。")
    records = []

    def entity(body):
        record = f"#{len(records) + 1}={body};"
        records.append(record)
        return f"#{len(records)}"

    from collections import Counter

    points = {}
    directions = {}
    planes = {}
    edges = Counter()
    faces = []

    def real(value):
        text = format(float(value), ".12g").upper()
        mantissa, sep, exponent = text.partition("E")
        return mantissa + ("" if "." in mantissa else ".") + sep + exponent

    def plane_ref(point, normal):
        axis = tuple(round(d, 8) for d in normal)
        key = (axis, round(_dot(point, axis), 6))
        if key not in planes:
            if axis not in directions:
                coords = ",".join(real(d) for d in axis)
                directions[axis] = entity(f"DIRECTION('',({coords}))")
            place = entity(f"AXIS2_PLACEMENT_3D('',{point_ref(point)},{directions[axis]},$)")
            planes[key] = entity(f"PLANE('',{place})")
        return planes[key]

    def point_ref(point):
        key = tuple(round(v, 4) for v in point) if simplified else tuple(point)
        if key not in points:
            coords = ",".join(real(value) for value in key)
            points[key] = entity(f"CARTESIAN_POINT('',({coords}))")
        return points[key]

    def add_face(outer, holes=()):
        bounds = []
        normal = _newell(outer)
        for index, points_in_loop in enumerate((outer, *holes)):
            if len(points_in_loop) < 3:
                continue
            if index and _dot(normal, _newell(points_in_loop)) > 0:
                points_in_loop = list(reversed(points_in_loop))
            refs = []
            for point in points_in_loop:
                ref = point_ref(point)
                if not refs or ref != refs[-1]:
                    refs.append(ref)
            if len(refs) > 1 and refs[0] == refs[-1]:
                refs.pop()
            if len(set(refs)) < 3:
                if index == 0:
                    return
                continue
            edges.update(tuple(sorted((refs[i - 1], ref))) for i, ref in enumerate(refs))
            loop = entity(f"POLY_LOOP('',({','.join(refs)}))")
            kind = "FACE_OUTER_BOUND" if index == 0 else "FACE_BOUND"
            bounds.append(entity(f"{kind}('',{loop},.T.)"))
        if bounds:
            plane = plane_ref(outer[0], normal)
            faces.append(entity(f"FACE_SURFACE('',({','.join(bounds)}),{plane},.T.)"))

    outlines = mesh.get("exterior_faces") or []
    if outlines:
        if simplified:
            outlines = _compact_boundaries(outlines, tolerance)
        for face in outlines:
            outer = face["outer"]
            if face["plane"]:
                # 一个平面对应一个 STEP 面，保留凹边和孔，不写入三角接缝。
                add_face(outer, face["holes"])
            else:
                tris = _face_tris(outer, face["normal"], holes=face["holes"], detail=True)
                for polygon in _planar_pairs(tris):
                    add_face(polygon)
    else:
        for triangle in triangles:
            add_face([vertices[index] for index in triangle])
    if not faces:
        raise ValueError("模型外形为空，无法保存到图库。")
    closed = all(count == 2 for count in edges.values())
    if closed:
        shell = entity(f"CLOSED_SHELL('',({','.join(faces)}))")
        model = entity(f"FACETED_BREP('',{shell})")
        representation = "FACETED_BREP_SHAPE_REPRESENTATION"
    else:
        # 限制开放壳的规模，避免 CAD 内核在单个巨型壳内做全量配对。
        shells = [entity(f"OPEN_SHELL('',({','.join(faces[i:i+200])}))")
                  for i in range(0, len(faces), 200)]
        model = entity(f"SHELL_BASED_SURFACE_MODEL('',({','.join(shells)}))")
        representation = "MANIFOLD_SURFACE_SHAPE_REPRESENTATION"
    length = entity("(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.))")
    angle = entity("(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.))")
    solid_angle = entity("(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT())")
    uncertainty = entity(
        f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.001),{length},'','')")
    context = entity(
        "(GEOMETRIC_REPRESENTATION_CONTEXT(3)"
        f" GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({uncertainty}))"
        f" GLOBAL_UNIT_ASSIGNED_CONTEXT(({length},{angle},{solid_angle}))"
        " REPRESENTATION_CONTEXT('',''))")
    shape_rep = entity(f"{representation}('',({model}),{context})")
    app = entity("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
    entity(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{app})")
    product_context = entity(f"PRODUCT_CONTEXT('',{app},'mechanical')")
    product = entity(f"PRODUCT('Exterior','Exterior','',({product_context}))")
    formation = entity(f"PRODUCT_DEFINITION_FORMATION('','',{product})")
    definition_context = entity(f"PRODUCT_DEFINITION_CONTEXT('part definition',{app},'design')")
    definition = entity(f"PRODUCT_DEFINITION('design','',{formation},{definition_context})")
    shape = entity(f"PRODUCT_DEFINITION_SHAPE('','',{definition})")
    entity(f"SHAPE_DEFINITION_REPRESENTATION({shape},{shape_rep})")
    description = "Simplified exterior" if simplified else "Detailed exterior"
    header = (
        "ISO-10303-21;\nHEADER;\n"
        f"FILE_DESCRIPTION(('{description}'),'2;1');\n"
        "FILE_NAME('exterior.stp','',(''),(''),'OrangeCircuit','OrangeCircuit','');\n"
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n")
    return (header + "\n".join(records) + "\nENDSEC;\nEND-ISO-10303-21;\n").encode("ascii")


def mesh_step_bytes(mesh, *, simplified=True, original=None):
    """精简仅优化曲边，生成文件更大时复用原件。详细模式直接保留原件。"""
    if original and not simplified:
        return original
    data = _write_mesh_step(mesh, simplified=simplified)
    return original if original and len(original) <= len(data) else data


def pack_model(mesh, step_data):
    """无损压缩完整网格和图库同步副本，保留 CAD 实体。"""
    blob = gzip.compress(dumps_mesh(mesh).encode("utf-8"), 6, mtime=0)
    return blob, gzip.compress(step_data, 6, mtime=0)


def mesh_stats(mesh):
    """A1-3：网格几何指纹（顶点数 / 三角面数 / 包围盒），用于断言同一份几何。

    包围盒按顶点统一保留 3 位小数后比较，避免浮点序列化误差。
    """
    verts = (mesh or {}).get("verts") or []
    faces = (mesh or {}).get("faces") or []
    if not verts:
        return (0, len(faces), None)
    xs = [round(float(v[0]), 3) for v in verts]
    ys = [round(float(v[1]), 3) for v in verts]
    zs = [round(float(v[2]), 3) for v in verts]
    return (len(verts), len(faces),
            (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)))


def loads_mesh(text):
    """容错解析：附件不存在 / 版本不符时返回 None；支持 gzip 压缩的网格 JSON。"""
    if isinstance(text, (bytes, bytearray)):
        raw = bytes(text)
        if raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except (OSError, EOFError):
                return None
        text = raw.decode("utf-8", "ignore")
    try:
        data = json.loads(text or "")
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if not data.get("verts") or not data.get("faces"):
        return None
    return data


def projection_outline(projection, min_step=0.5):
    """把投影轮廓拍平成「线段列表」：[(x0,y0,x1,y1), ...]，便于光栅化。"""
    out = []
    for poly in projection["polys"]:
        n = len(poly)
        for i in range(n):
            a = poly[i]
            b = poly[(i + 1) % n]
            if math.hypot(b[0] - a[0], b[1] - a[1]) < min_step:
                continue
            out.append((a[0], a[1], b[0], b[1]))
    return out
