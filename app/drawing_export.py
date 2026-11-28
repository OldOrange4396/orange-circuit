"""PDF links and editable DXF output from the Qt drawing paths."""

import math
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree


def write_linked_pdf(path, data, marks, destinations):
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
                "zoom": 1.5,
            })
        _replace_bytes(path, document.tobytes(garbage=3, deflate=True))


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


def write_drawing_dxf(path, pdf, *, monochrome=False, outlines=(), gap_mm=0, svg_pages=None):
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
    document.saveas(path)
    return len(model)
