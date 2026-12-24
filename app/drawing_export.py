"""PDF links and editable DXF output from the Qt drawing paths."""

import json
import math
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree


def _borderless_link(document, xref):
    document.xref_set_key(xref, "Border", "[0 0 0]")
    document.xref_set_key(xref, "BS", "<</W 0>>")
    document.xref_set_key(xref, "H", "/N")


def _focus_script(document, refs):
    """Keep navigation independent of optional Acrobat JavaScript."""
    import pymupdf

    data = json.dumps(refs, separators=(",", ":"))
    script = """
(function(doc,refs){
    if (typeof app === "undefined" || !/^(WIN|MAC|UNIX)$/.test(app.platform)) return;
    function toggle(list,hidden){
        for(var i=0;i<list.length;i++){
            try {
                var a=doc.getAnnot(list[i][0],"oc_focus_"+list[i][1]);
                if(a) a.hidden=hidden;
            } catch(e){}
        }
    }
    toggle(doc.ocLastFocus || [],true);
    toggle(refs,false);
    doc.ocLastFocus=refs;
})(this,%s);
""" % data
    action = document.get_new_xref()
    document.update_object(action, "<</S /JavaScript /JS %s /OCFocus %s>>" % (
        pymupdf.get_pdf_str(script), pymupdf.get_pdf_str(data)))
    return action


def _apply_navigation(document, toc=None, links=None, focus_boxes=None, *, on_progress=None):
    """给已打开的 PyMuPDF 文档写入书签（左侧面板）、页内互跳链接与默认隐藏的定位批注。

    toc         : [(level, title, page_index, (x_norm, y_norm) | None[, focus_key]), ...]
    links       : [(src_page, (l, t, r, b) 归一化, dst_page, (x_norm, y_norm)[, focus_key[, zoom]]), ...]
    focus_boxes : {focus_key: (page_index, (l, t, r, b) 归一化[, style])
                              或 ("wire_lines", [(page_index, [(x0, y0), (x1, y1), ...]), ...])}
                  style='blue_box'（默认，图纸侧蓝色虚线定位框）或 'purple_fill'（列表侧紫色高亮底色）；
                  'wire_lines' 是同一目标的多条跨页折线。
    批注自身默认隐藏。跳转使用标准 GoTo，桌面阅读器可通过附加脚本显示当前目标。
    """
    import pymupdf

    def _emit(frac, msg):
        if on_progress is not None:
            on_progress(frac, msg)

    targets = {}
    items_boxes = (list(focus_boxes.items()) if isinstance(focus_boxes, dict)
                   else list(enumerate(focus_boxes or ())))

    def register(key, annot):
        # 手机阅读器常忽略 /OC。即使不支持交互动作，也必须默认无框且不打印。
        flags = (annot.flags | pymupdf.PDF_ANNOT_IS_HIDDEN) & ~pymupdf.PDF_ANNOT_IS_PRINT
        annot.set_flags(flags)
        annot.update()
        name = f"oc_focus_{annot.xref}"
        document.xref_set_key(annot.xref, "NM", f"({name})")
        targets.setdefault(key, []).append((annot.parent.number, annot.xref))

    total_boxes = max(1, len(items_boxes))
    for bi, (key, spec) in enumerate(items_boxes):
        if bi % 30 == 0:
            _emit(0.10 + 0.30 * (bi / total_boxes), "正在生成交互高亮批注…")
        if isinstance(spec, (tuple, list)) and spec and spec[0] == "wire_lines":
            for seg in (spec[1] or ()):
                page_idx, pts = seg[0], seg[1]
                rgb = seg[2] if len(seg) >= 3 and seg[2] is not None else (0.0, 0.72, 1.0)
                opacity = float(seg[3]) if len(seg) >= 4 and seg[3] is not None else 0.68
                if not (0 <= page_idx < document.page_count) or len(pts) < 2:
                    continue
                page = document[page_idx]
                paper = page.rect
                pdf_pts = [
                    pymupdf.Point(
                        max(0.0, min(1.0, float(x))) * paper.width,
                        max(0.0, min(1.0, float(y))) * paper.height,
                    )
                    for x, y in pts
                ]
                if len(pdf_pts) < 2:
                    continue
                annot = page.add_polyline_annot(pdf_pts)
                annot.set_colors(stroke=rgb)
                annot.set_border(width=4.5)
                annot.set_opacity(opacity)
                register(key, annot)
            continue
        page_idx, rect = spec[0], spec[1]
        if not 0 <= page_idx < document.page_count:
            continue
        style = spec[2] if len(spec) >= 3 else "blue_box"
        page = document[page_idx]
        paper = page.rect
        pad = 1.0 if style == "purple_fill" else 3.5
        box = pymupdf.Rect(
            rect[0] * paper.width - pad, rect[1] * paper.height - pad,
            rect[2] * paper.width + pad, rect[3] * paper.height + pad,
        ) & paper
        if box.is_empty:
            continue
        annot = page.add_rect_annot(box)
        if style == "purple_fill":
            annot.set_colors(stroke=(0.48, 0.14, 0.78), fill=(0.62, 0.28, 0.90))
            annot.set_border(width=1.0)
            annot.set_opacity(0.32)
        else:
            annot.set_colors(stroke=(0.08, 0.42, 0.90))
            annot.set_border(width=1.4, dashes=[4, 2])
        register(key, annot)

    actions = {}

    def focus_action(key):
        if not targets:
            return None
        if key not in targets:
            key = None
        if key not in actions:
            actions[key] = _focus_script(document, targets.get(key, []))
        return actions[key]

    def _make_goto_action(dst_page, point, zoom, focus_key):
        page_xref = document[dst_page].xref
        target = document[dst_page].rect
        if point is not None:
            px = round(point[0] * target.width, 2)
            py = round(target.height - point[1] * target.height, 2)
            dest_pdf = f"[{page_xref} 0 R /XYZ {px} {py} {zoom}]"
        else:
            dest_pdf = f"[{page_xref} 0 R /Fit]"
        act_x = document.get_new_xref()
        focus_ax = focus_action(focus_key)
        next_part = f" /Next {focus_ax} 0 R" if focus_ax is not None else ""
        document.update_object(act_x, f"<</Type /Action /S /GoTo /D {dest_pdf}{next_part}>>")
        return act_x

    # 2. 页内互跳链接（列表→图纸亮蓝色定位框；图纸→列表亮对应行紫色背景）
    link_list = list(links or ())
    total_links = max(1, len(link_list))
    for li, item in enumerate(link_list):
        if li % 30 == 0:
            _emit(0.42 + 0.35 * (li / total_links), "正在写入页内互跳链接…")
        src, rect, dst, point = item[:4]
        focus_key = item[4] if len(item) >= 5 else None
        zoom = item[5] if len(item) >= 6 else 2.6
        if not (0 <= src < document.page_count and 0 <= dst < document.page_count):
            continue
        page = document[src]
        paper = page.rect
        box = pymupdf.Rect(rect[0] * paper.width, rect[1] * paper.height,
                           rect[2] * paper.width, rect[3] * paper.height) & paper
        if box.is_empty:
            continue
        target = document[dst].rect
        page.insert_link({
            "kind": pymupdf.LINK_GOTO, "from": box, "page": dst,
            "to": pymupdf.Point(point[0] * target.width, point[1] * target.height),
            "zoom": zoom,
        })
        ann_type, ann_val = document.xref_get_key(page.xref, "Annots")
        if ann_type == "xref":
            ann_val = document.xref_object(int(ann_val.split()[0]))
        refs = re.findall(r"(\d+)\s+0\s+R", ann_val or "")
        if refs:
            lx = int(refs[-1])
            _borderless_link(document, lx)
            if targets:
                gx = _make_goto_action(dst, point, zoom, focus_key)
                document.xref_set_key(lx, "A", f"{gx} 0 R")

    # 3. 左侧书签（点击某个元件/插头书签仅亮该项蓝框，点击图纸/列表页书签清除高亮）
    if toc:
        _emit(0.80, "正在生成左侧导航书签…")
        entries = []
        focus_keys_for_toc = []
        last_level = 0
        for row in toc:
            level, title, page, point = row[:4]
            focus_key = row[4] if len(row) >= 5 else None
            if not (0 <= page < document.page_count):
                continue
            level = max(1, min(int(level), last_level + 1))
            last_level = level
            target = document[page].rect
            dest = {"kind": pymupdf.LINK_GOTO, "page": page, "zoom": 2.6 if point is not None else 0.0}
            if point is not None:
                dest["to"] = pymupdf.Point(point[0] * target.width, point[1] * target.height)
            entries.append([level, str(title), page + 1, dest])
            focus_keys_for_toc.append((page, point, focus_key))
        if entries:
            document.set_toc(entries)
            if targets:
                built = document.get_toc(simple=False)
                for b_item, (pg_i, pt_i, fk) in zip(built, focus_keys_for_toc):
                    ox = (b_item[3] or {}).get("xref")
                    if ox:
                        gx = _make_goto_action(pg_i, pt_i, 2.6 if pt_i is not None else 0.0, fk)
                        document.xref_set_key(ox, "A", f"{gx} 0 R")
            try:
                document.set_pagemode("UseOutlines")   # 打开 PDF 时默认展开左侧书签面板
            except Exception:
                pass


def add_pdf_navigation(path, toc=None, links=None, focus_boxes=None, *, on_progress=None):
    """对已写出的 PDF 文件追加书签、页内链接与屏幕定位框（原文件原子替换）。"""
    import pymupdf

    data = Path(path).read_bytes()
    with pymupdf.open(stream=data, filetype="pdf") as document:
        _apply_navigation(document, toc, links, focus_boxes, on_progress=on_progress)
        if on_progress is not None:
            on_progress(0.92, "正在保存 PDF 文件…")
        _replace_bytes(path, document.tobytes(garbage=2, deflate=True))
    if on_progress is not None:
        on_progress(1.0, "导出完成")


def write_linked_pdf(path, data, marks, destinations, toc=None, links=None, focus_boxes=None, *, on_progress=None):
    """Attach internal links using normalized drawing coordinates."""
    import pymupdf

    with pymupdf.open(stream=data, filetype="pdf") as document:
        for source, rect, uid in marks:
            if uid not in destinations:
                continue
            target, x, y = destinations[uid]
            paper = document[source].rect
            box = pymupdf.Rect(rect[0] * paper.width, rect[1] * paper.height,
                               rect[2] * paper.width, rect[3] * paper.height) & paper
            if box.is_empty:
                continue
            target_paper = document[target].rect
            document[source].insert_link({
                "kind": pymupdf.LINK_GOTO, "from": box, "page": target,
                "to": pymupdf.Point(x * target_paper.width, y * target_paper.height),
                "zoom": 2.6,
            })
            ann_type, ann_val = document.xref_get_key(document[source].xref, "Annots")
            if ann_type == "xref":
                ann_val = document.xref_object(int(ann_val.split()[0]))
            refs = re.findall(r"(\d+)\s+0\s+R", ann_val or "")
            if refs:
                _borderless_link(document, int(refs[-1]))
        _apply_navigation(document, toc, links, focus_boxes, on_progress=on_progress)
        if on_progress is not None:
            on_progress(0.92, "正在保存 PDF 文件…")
        _replace_bytes(path, document.tobytes(garbage=2, deflate=True))
    if on_progress is not None:
        on_progress(1.0, "导出完成")


def _replace_bytes(path, data):
    path = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(data)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _svg_drawing_text(svg, width, height):
    """Read original Unicode and its baseline from the Qt SVG paint engine."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor, QTransform

    root = ElementTree.fromstring(svg)
    left, top, w, h = map(float, root.attrib["viewBox"].split())
    sx, sy = width / w, height / h

    def visit(element, parent):
        transform = parent
        value = element.get("transform", "")
        if matrix := re.fullmatch(r"matrix\(([^)]+)\)", value):
            transform = QTransform(*map(float, re.split(r"[,\s]+", matrix[1].strip()))) * parent
        if element.tag.rsplit("}", 1)[-1] == "text":
            text = "".join(element.itertext()).strip()
            if text:
                origin = transform.map(QPointF(float(element.get("x", 0)), float(element.get("y", 0))))
                baseline = transform.map(QPointF(1, 0)) - transform.map(QPointF())
                vertical = transform.map(QPointF(0, 1)) - transform.map(QPointF())
                size = float(element.get("font-size", "12").removesuffix("px"))
                color = QColor(element.get("fill", "#000000"))
                yield (text, ((origin.x() - left) * sx, (origin.y() - top) * sy),
                       (baseline.x() * sx, baseline.y() * sy),
                       size * math.hypot(vertical.x() * sx, vertical.y() * sy),
                       (color.redF(), color.greenF(), color.blueF()))
        else:
            for child in element:
                yield from visit(child, transform)

    yield from visit(root, QTransform())


def _pdf_drawing_text(page, pymupdf):
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                rgb = tuple(c / 255 for c in span["color"].to_bytes(3, "big"))
                yield span["text"].strip(), span["origin"], line["dir"], span["size"], rgb


def write_drawing_dxf(path, pdf, *, monochrome=False, outlines=(), gap_mm=0, svg_pages=None, report=None):
    """Export true-size vector paths and Unicode CAD text from the drawing."""
    import pymupdf
    from .cabinet_dxf import new_drawing

    document = new_drawing()
    document.styles.get("Standard").dxf.font = "msyh.ttc"
    for layer in ("DRAWING", "TEXT", "CONNECTOR"):
        document.layers.new(layer, dxfattribs={"color": 7})
    model = document.modelspace()
    unit = 25.4 / 72
    offset = 0.0

    def attributes(layer, color):
        result = {"layer": layer, "color": 7}
        if not monochrome and color is not None:
            rgb = tuple(round(c * 255) for c in color)
            if len(set(rgb)) > 1:
                result["true_color"] = int.from_bytes(bytes(rgb), "big")
        return result

    with pymupdf.open(stream=pdf, filetype="pdf") as source:
        for index, page in enumerate(source):
            if report:
                report(45 + 45 * index // len(source), f"正在转换 DXF {index + 1}/{len(source)}…")
            def point(p):
                return offset + p[0] * unit, (page.rect.height - p[1]) * unit

            for drawing in page.get_drawings():
                stroke = drawing.get("color")
                fill = drawing.get("fill")
                has_fill = fill is not None and min(fill) < 0.99
                if stroke is None and not has_fill:
                    continue
                attrs = attributes("DRAWING", stroke or fill)
                polygon = []
                for kind, *item in drawing["items"]:
                    if kind == "l":
                        a, b = map(point, item)
                        model.add_line(a, b, dxfattribs=attrs)
                        if not polygon:
                            polygon.append(a)
                        polygon.append(b)
                    elif kind == "c":
                        curve = [point(p) for p in item]
                        if len(set(curve)) > 1:
                            model.add_open_spline(curve, degree=3, dxfattribs=attrs)
                        if not polygon:
                            polygon.append(curve[0])
                        for k in range(1, 9):
                            t = k / 8
                            s = 1 - t
                            weights = (s ** 3, 3 * s * s * t, 3 * s * t * t, t ** 3)
                            polygon.append(tuple(sum(w * p[axis] for w, p in zip(weights, curve))
                                                 for axis in range(2)))
                    elif kind in ("re", "qu"):
                        rect = item[0]
                        vertices = ((rect.tl, rect.tr, rect.br, rect.bl) if kind == "re" else
                                    (rect.ul, rect.ur, rect.lr, rect.ll))
                        model.add_lwpolyline(list(map(point, vertices)), close=True, dxfattribs=attrs)
                # Filled connection dots are short closed curves in the PDF.
                if has_fill and 3 <= len(polygon) <= 40 and polygon[0] == polygon[-1]:
                    hatch = model.add_hatch(dxfattribs=attributes("DRAWING", fill))
                    hatch.paths.add_polyline_path(polygon[:-1], is_closed=True)
            texts = (_pdf_drawing_text(page, pymupdf) if svg_pages is None else
                     _svg_drawing_text(svg_pages[index], page.rect.width, page.rect.height))
            for text, origin, (dx, dy), size, rgb in texts:
                if text:
                    attrs = attributes("TEXT", rgb)
                    attrs["insert"] = point(origin)
                    model.add_text(text, height=max(0.1, size * unit * 0.8),
                                   rotation=math.degrees(math.atan2(-dy, dx)), dxfattribs=attrs)
            offset += page.rect.width * unit + gap_mm

    for a, b in outlines:
        model.add_line(a, b, dxfattribs={"layer": "CONNECTOR", "color": 7})
    if len(model):
        from ezdxf.bbox import extents

        bounds = extents(model, fast=True)
        if bounds.has_data:
            document.set_modelspace_vport(height=max(10, bounds.size.y * 1.1),
                                          center=(bounds.center.x, bounds.center.y))
    if report:
        report(92, "正在保存 DXF…")
    document.saveas(path)
    return len(model)
