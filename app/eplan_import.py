"""EPLAN parts exchange. Read archives as data only, never install macros."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import io
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import tempfile
import zipfile
from xml.etree import ElementTree as ET

from .db import resolve_variant


def _basename(value):
    return PurePosixPath(value.replace("\\", "/")).name


def _members(data):
    if data.startswith(b"7z\xbc\xaf\x27\x1c"):
        # Windows ships bsdtar. Convert in a private directory without extracting
        # archive-supplied paths, links or executables to disk.
        tool = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "parts.edz"
            archive.write_bytes(data)
            with tempfile.TemporaryFile() as stream:
                result = subprocess.run([str(tool) if os.name == "nt" else "bsdtar",
                                         "-cf", "-", "--format", "pax", "@parts.edz"],
                                        cwd=folder, stdout=stream, stderr=subprocess.PIPE,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if result.returncode:
                    raise ValueError("无法读取 EDZ，文件可能已损坏或加密。")
                stream.seek(0)
                with tarfile.open(fileobj=stream, mode="r:") as tar:
                    for entry in tar:
                        if entry.isfile() and _supported(entry.name):
                            yield entry.name, tar.extractfile(entry).read()
    elif zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            for entry in package.infolist():
                if not entry.is_dir() and _supported(entry.filename):
                    yield entry.filename, package.read(entry)
    else:
        raise ValueError("无法识别此文件，请使用 EPLAN 部件 XML、EDZ 或 ZIP。")


def _supported(name):
    return name.lower().endswith((".xml", ".edz", ".ema", ".ems", ".stp", ".step", ".dxf"))


def _text(raw):
    values = re.findall(r"([a-z?]{2}_[a-z?]{2})@([^;]*)", raw or "", re.I)
    if not values:
        return (raw or "").strip()
    translations = {key.lower(): text.strip() for key, text in values if text.strip()}
    return next((translations[k] for k in ("zh_cn", "zh_tw", "??_??", "en_us", "en_gb")
                 if k in translations), next(iter(translations.values()), ""))


def _dimension(value, unit):
    try:
        number = float(value.replace(",", ".")) * {"inch": 25.4, "in": 25.4, "cm": 10}.get(unit, 1)
        return number if math.isfinite(number) and number > 0 else 0.
    except (ValueError, AttributeError):
        return 0.


@dataclass
class Part:
    code: str
    model: str
    description: str
    maker: str
    size: tuple
    groups: dict
    references: list
    macro: tuple = ()
    step: tuple = ()
    variant: str = ""

    @property
    def name(self):
        return self.model + (" · " + self.variant if self.variant else "")


def _parts(root, category):
    unit = root.get("length-unit", "mm").lower()
    for part in root.iter("part"):
        attrs = part.attrib
        code = attrs.get("P_ARTICLE_PARTNR", "").strip()
        if not code:
            continue
        variants = [n for n in part if re.fullmatch(r"variant\d*", n.tag)] or [part]
        for index, version in enumerate(variants, 1):
            a = {**attrs, **version.attrib}
            model = a.get("P_ARTICLE_TYPENR") or a.get("P_ARTICLE_ORDERNR") or code
            groups = defaultdict(list)
            templates = list(version.iter("functiontemplate"))
            if version is not part:
                templates = part.findall("functiontemplate") + templates
            for number, template in enumerate(templates, 1):
                t = {k.lower(): v.strip() for k, v in template.attrib.items()}
                terminal = t.get("terminalnr", "")
                plug = t.get("plugdesignation") or t.get("nesteddevicetag")
                if category in ("controller", "cabinet"):
                    plug = plug or terminal
                if category == "terminal":
                    plug = plug or t.get("idx1") or "1"
                if (not plug and category in ("relay", "contactor") and len(templates) > 1
                        and len(t.get("connectiondesignation", "").splitlines()) > 1):
                    plug = str(number)
                points = t.get("connectiondesignation") or terminal
                desc = t.get("connectiondescription") or t.get("description") or ""
                labels = desc.splitlines()
                for i, pin in enumerate(points.splitlines()):
                    pin = pin.strip()
                    if pin:
                        groups[plug or "1"].append((pin, _text(labels[i] if i < len(labels) else ""),
                                                    _text(t.get("additionaldescription", ""))))
            refs = [v for k, v in a.items() if "MACRO" in k or v.lower().endswith((".stp", ".step"))]
            refs += [n.get("symbolmacro") for n in templates if n.get("symbolmacro")]
            yield Part(code, model, " ".join(filter(None, (_text(a.get("P_ARTICLE_DESCR%d" % i))
                                                            for i in range(1, 4)))),
                       a.get("P_ARTICLE_MANUFACTURER", ""),
                       tuple(_dimension(a.get("P_ARTICLE_" + key), unit)
                             for key in ("WIDTH", "HEIGHT", "DEPTH")),
                       dict(groups), refs, variant=(version.get("P_ARTICLE_VARIANT") or str(index))
                       if len(variants) > 1 else "")


def read_parts(path, category):
    path = Path(path)
    if path.suffix.lower() == ".xml":
        files = [(path.name, path.read_bytes())]
        # Resolve only adjacent, explicitly related files, never absolute paths from XML.
        siblings = [p for p in path.parent.iterdir() if p.is_file() and not p.is_symlink()
                    and p.suffix.lower() in (".ema", ".ems", ".stp", ".step", ".dxf")]
    else:
        files = list(_members(path.read_bytes()))
        siblings = []
    result = []

    def collect(entries, depth=0):
        parts, assets = [], defaultdict(list)
        references = defaultdict(list)
        nested = []
        for name, data in entries:
            base = _basename(name)
            if base.lower().endswith(".edz") and depth == 0:
                nested.append(data)
            elif base.lower().endswith(".xml"):
                try:
                    root = ET.fromstring(data)
                except ET.ParseError:
                    if len(entries) == 1:
                        raise
                    continue
                for node in root.iter():
                    node.tag = node.tag.split("}")[-1].lower()
                if root.tag == "manifest":
                    for package in root.iter("package"):
                        if package.get("type") == "part":
                            references[package.get("key")].extend(
                                entry.get("locator") for entry in package.iter("item")
                                if entry.get("locator"))
                    continue
                parts.extend(_parts(root, category))
            else:
                assets[base.casefold()].append((base, data))
        for sibling in siblings:
            assets[sibling.name.casefold()].append((sibling.name, sibling))
        for data in nested:
            inner = list(_members(data))
            names = {_basename(n).casefold() for n, _ in inner}
            inner.extend(asset for key, items in assets.items() if key not in names for asset in items)
            collect(inner, depth + 1)
        for item in parts:
            item.references.extend(references[item.code])
            def match(suffixes):
                candidates = [_basename(ref).casefold() for ref in item.references]
                candidates.extend((stem + ext).casefold() for stem in (item.model, item.code)
                                  for ext in suffixes)
                for key in candidates:
                    if key.endswith(suffixes) and len(assets.get(key, [])) == 1:
                        filename, blob = assets[key][0]
                        return filename, blob.read_bytes() if isinstance(blob, Path) else blob
                return ()
            item.macro = match((".ema", ".ems", ".dxf"))
            item.step = match((".stp", ".step"))
            result.append(item)
    collect(files)
    if not result:
        raise ValueError("没有找到带部件编号的 EPLAN 部件记录。请从部件管理导出 EDZ 或 XML。")
    return result


def _xy(value):
    x, y, *_ = value.split("/")
    point = float(x), float(y)
    if not all(math.isfinite(v) for v in point):
        raise ValueError("宏坐标无效")
    return point


def _macro_geometry(part):
    """Read the 2D PXF primitives and connection anchors used by Preventa macros."""
    if not part.macro or part.macro[0].lower().endswith(".dxf"):
        return None
    root = ET.fromstring(part.macro[1])
    variants = [n for n in root.iter("MacroVariant") if n.get("MacroFuncType") == "1"]
    if not variants:
        return None
    expected = Counter(p[0] for pins in part.groups.values() for p in pins)

    def rank(v):
        codes = {n.get("P20100_1") for n in v.iter("P11")}
        names = {n.get("A185") for n in v.iter("O17")} - {None, ""}
        return part.code in codes, len(names & expected.keys()), len(names)

    macro = max(variants, key=rank)
    pins, lines, boxes, texts = defaultdict(list), [], [], []
    for node in macro.iter():
        a = node.attrib
        if node.tag == "O17":
            placement = node.find("S40x1201")
            if placement is None or not placement.get("A762"):
                continue
            x, y = _xy(placement.get("A762"))
            label = a.get("A185", "").strip()
            if label:
                pins[label].append((x, y))
            elif a.get("A190") and a.get("A191"):
                dx, dy = _xy(a["A190"])
                ex, ey = _xy(a["A191"])
                boxes.append(((x+dx, y+dy), (x+ex, y+ey)))
        elif node.tag == "O31" and "A531" in a and "A532" in a:
            lines.append((_xy(a["A531"]), _xy(a["A532"])))
        elif node.tag == "O89" and "A1651" in a and "A1652" in a:
            boxes.append((_xy(a["A1651"]), _xy(a["A1652"])))
        elif node.tag == "O34" and a.get("A621"):
            poly = [_xy(v) for v in a["A621"].split(";") if v]
            lines.extend(zip(poly, poly[1:] + poly[:1]))
        elif node.tag == "O30" and a.get("A511") and a.get("A501"):
            texts.append((_xy(a["A501"]), _text(a["A511"])))
    if not pins or (expected and {k: len(v) for k, v in pins.items()} != expected) or not (boxes or lines):
        return None
    coords = [pt for pts in pins.values() for pt in pts] + [pt for pair in lines + boxes for pt in pair]
    xs, ys = zip(*coords)
    cx, cy = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
    scale = 2.5

    def project(point):
        return round((point[0]-cx)*scale, 3), round((cy-point[1])*scale, 3)

    shapes = []
    for a, b in boxes:
        x, y = project(a)
        u, v = project(b)
        shapes.append(dict(type="rect", x=min(x,u), y=min(y,v), w=abs(x-u), h=abs(y-v)))
    for a, b in lines:
        x, y = project(a)
        u, v = project(b)
        shapes.append(dict(type="line", x1=x, y1=y, x2=u, y2=v))
    for pt, text in texts:
        x, y = project(pt)
        if text and (part.code in {n.get("P20100_1") for n in macro.iter("P11")}
                     or not any(c.isdigit() for c in text)):
            shapes.append(dict(type="text", x=x, y=y, text=text, size=6, anchor="center"))
    return dict(w=max(20, (max(xs)-min(xs))*scale), h=max(20, (max(ys)-min(ys))*scale),
                shapes=shapes), {key: [project(pt) for pt in pts] for key, pts in pins.items()}


def _symbol(pins, geometry=None, dxf=None):
    count = len(pins)
    if geometry:
        sym, coordinates = geometry
    else:
        w, h = 100., max(60., math.ceil(count / 2) * 20.)
        if dxf:
            ratio = min((w-10)/dxf["source_w"], (h-10)/dxf["source_h"])
            w0, h0 = dxf["source_w"]*ratio, dxf["source_h"]*ratio
            shape = dict(dxf, x=-w0/2, y=-h0/2, w=w0, h=h0)
        else:
            shape = dict(type="rect", x=-w/2, y=-h/2, w=w, h=h)
        sym = dict(w=w, h=h, shapes=[shape])
    dots = []
    occurrence = Counter()
    for i, (pid, label) in enumerate(pins):
        if geometry:
            x, y = coordinates[label][occurrence[label]]
            occurrence[label] += 1
        else:
            x, y = (-1 if i % 2 == 0 else 1)*sym["w"]/2, (i//2 - (math.ceil(count/2)-1)/2)*20
        vertical = geometry and abs(y)/sym["h"] >= 0.35
        dots.append(dict(pin_id=pid, x=x, y=y, label=label, color="#d32f2f", show_label=True,
                         lr_x=0 if vertical else (12 if x < 0 else -12),
                         lr_y=(-19 if y < 0 else 19) if vertical else 0, lr_anchor="center"))
    return dict(sym, pins=dots, pin_radius=3, labels=[dict(type="text", text="{element}", scope="part",
                x=0, y=-sym["h"]/2-24, size=8, anchor="center", stroke="#212121")])


def prepare_part(part, category):
    """Build an editable symbol with temporary IDs, remapped on commit."""
    from .canvas import default_pin_template
    geometry = dxf = None
    if part.macro:
        try:
            if part.macro[0].lower().endswith(".dxf"):
                from .dxf_symbol import read_dxf
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "symbol.dxf"
                    path.write_bytes(part.macro[1])
                    dxf = read_dxf(str(path))
            else:
                geometry = _macro_geometry(part)
        except (ET.ParseError, ValueError, TypeError, KeyError, IndexError):
            pass
    groups = part.groups
    if not groups and part.macro and part.macro[0].lower().endswith(".ems"):
        # Symbol macros can split one controller across several pages. Ignore
        # duplicate contact views; do not invent physical plug designations.
        try:
            root = ET.fromstring(part.macro[1])
            seen = set()
            groups = {}
            for variant_node in root.iter("MacroVariant"):
                if variant_node.get("MacroFuncType") != "1":
                    continue
                labels = [n.get("A185").strip() for n in variant_node.iter("O17")
                          if n.get("A185", "").strip()]
                new = [(label, "", "") for label in labels if label not in seen]
                if new:
                    groups["宏 " + variant_node.get("VariantId", str(len(groups)))] = new
                    seen.update(labels)
        except ET.ParseError:
            pass
    if not groups and geometry:
        groups = {"1": [(pin, "", "") for pin, pts in geometry[1].items() for _ in pts]}
    variant = resolve_variant(category, "auto")
    if category == "terminal":
        variant = "terminal"
    elif len(groups) > 1 and variant != "multipage":
        variant = "split"
    elif len(groups) <= 1 and variant == "split":
        variant = "simple"
    symbol, connectors = {}, []
    seq = 0
    for cid, (plug, points) in enumerate(groups.items(), 1):
        pins = []
        for name, _, _ in points:
            seq += 1
            pins.append((seq, name))
        connectors.append(dict(id=cid, number=plug, pins=pins, details=points,
                               symbol=_symbol(pins) if variant == "split" else None))
    if variant == "simple":
        symbol = _symbol(connectors[0]["pins"] if connectors else [], geometry, dxf)
    elif variant in ("multipage", "terminal"):
        symbol = {"pin_template": default_pin_template()}
    kind = ("EPLAN 宏图形与点位" if geometry and variant == "simple" else
            "DXF 图形，点位自动排布" if dxf and variant == "simple" else "按点位生成")
    return dict(symbol=symbol, connectors=connectors, variant=variant, kind=kind)


def save_part(db, scope, category, subcategory, part, prepared, model=None):
    """Commit one complete part atomically, without changing project snapshots."""
    schema = "glib" if scope == "global" else "main"
    if db._device_by_name(part.name):
        raise ValueError("已存在同名零部件，未覆盖")
    size, attachments = model or (part.size, [])
    attachments = list(attachments)
    if part.macro:
        attachments.append(part.macro)
    remark = "\n".join(filter(None, (part.description, part.maker, "EPLAN " + part.code)))
    with db.conn:
        if scope == "global":
            db._persist_global_category(category)
        did = db.conn.execute(
            f"INSERT INTO {schema}.devices(category, subcategory, name, part_number, remark, "
            "symbol_variant, layout_w, layout_h, layout_d, symbol) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (category, subcategory, part.name, part.code, remark, prepared["variant"], *size, "")).lastrowid
        db._apply_device_template(schema, did, prepared, "")
        rows = db.conn.execute(f"SELECT id FROM {schema}.connectors WHERE device_id=? ORDER BY sort_order",
                               (did,)).fetchall()
        for row, conn in zip(rows, prepared["connectors"]):
            db.conn.executemany(f"UPDATE {schema}.pins SET description=?, definition=? "
                                "WHERE connector_id=? AND sort_order=?",
                                [(desc, definition, row[0], i)
                                 for i, (_, desc, definition) in enumerate(conn["details"])])
        db.conn.executemany(f"INSERT INTO {schema}.attachments(device_id,filename,data) VALUES(?,?,?)",
                            [(did, name, data) for name, data in attachments])
    return did
