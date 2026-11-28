"""Editable, millimetre-based DXF for cabinet drawings."""

import io
import math
from pathlib import Path


def new_drawing():
    import ezdxf

    return ezdxf.new("R2013", units=4)


def save_cutout_dxf(path, source, decode_text, texts=()):
    import ezdxf
    from ezdxf.fonts import fonts

    doc = ezdxf.read(io.StringIO(source))
    doc.dxfversion = "AC1027"
    doc.units = 4
    doc.styles.get("Standard").dxf.font = "msyh.ttc"
    model = doc.modelspace()
    for entity in model.query("TEXT"):
        entity.dxf.text = decode_text(entity.dxf.text)
    styles = {}
    for layer, text, baseline, height, angle, family, color in texts:
        if family not in styles:
            face = fonts.font_manager.find_best_match(family=family)
            styles[family] = "Standard"
            if face is not None and face.filename:
                style = "CutoutText%d" % len(styles)
                doc.styles.new(style, dxfattribs={"font": face.filename})
                styles[family] = style
        entity = model.add_text(text, height=height, rotation=angle, dxfattribs={
            "layer": layer, "insert": baseline, "style": styles[family],
        })
        if color.isValid():
            entity.rgb = color.getRgb()[:3]
    doc.saveas(path)


def _rgb(color):
    return tuple(round(v * 255) for v in color[:3])


def write_layout_dxf(path, pdf, page_height, boards, footprints, texts):
    """Transfer the layout painter's paths, text and images to CAD model space."""
    import pymupdf

    path = Path(path)
    doc = new_drawing()
    doc.styles.get("Standard").dxf.font = "msyh.ttc"
    for layer, aci in (("PANEL", 7), ("LAYOUT", 7), ("TEXT", 3),
                       ("IMAGES", 7), ("MEASURE", 8)):
        doc.layers.new(layer, dxfattribs={"color": aci})
    model = doc.modelspace()
    points_per_mm = 72 / 25.4

    def point(p):
        return (p[0] / points_per_mm, page_height - p[1] / points_per_mm)

    for x, y, width, height in boards:
        board = [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]
        model.add_lwpolyline(board, close=True, dxfattribs={"layer": "PANEL"})
    for outline in footprints:
        model.add_lwpolyline(outline, close=True, dxfattribs={"layer": "MEASURE"})

    with pymupdf.open(stream=pdf, filetype="pdf") as source:
        page = source[0]
        folder = path.parent / (path.stem + "_images")
        images = {}
        masks = {img[0]: img[1] for img in page.get_images()}
        for image in page.get_image_info(xrefs=True):
            xref = image["xref"]
            if not xref:
                continue
            if xref not in images:
                pixels = pymupdf.Pixmap(source, xref)
                mask = masks.get(xref)
                if mask and not pixels.alpha:
                    pixels = pymupdf.Pixmap(pixels, pymupdf.Pixmap(source, mask))
                if pixels.colorspace and pixels.colorspace.n > 3:
                    pixels = pymupdf.Pixmap(pymupdf.csRGB, pixels)
                folder.mkdir(exist_ok=True)
                name = f"image-{xref}.png"
                pixels.save(folder / name)
                images[xref] = doc.add_image_def(
                    f"./{folder.name}/{name}", (pixels.width, pixels.height))
            ax, ay, bx, by, cx, cy = image["transform"]
            entity = model.add_image(
                images[xref], point((cx + bx, cy + by)),
                (math.hypot(ax, ay) / points_per_mm, math.hypot(bx, by) / points_per_mm),
                rotation=math.degrees(math.atan2(-ay, ax)), dxfattribs={"layer": "IMAGES"})
            entity.dxf.flags = 1 | 2 | 8  # show image, keep during zoom, use PNG transparency

        for drawing in page.get_drawings():
            color = drawing.get("color") or drawing.get("fill")
            if color is None:
                continue
            rgb = _rgb(color)
            if rgb == (255, 255, 255):
                continue
            attrs = {"layer": "LAYOUT"}
            if max(rgb) > 60:
                attrs["true_color"] = int.from_bytes(bytes(rgb), "big")
            for item in drawing["items"]:
                kind, *data = item
                if kind == "l":
                    model.add_line(point(data[0]), point(data[1]), dxfattribs=attrs)
                elif kind == "c":
                    model.add_open_spline([point(p) for p in data], dxfattribs=attrs)
                elif kind == "re":
                    rect = data[0]
                    tl, br = point(rect.tl), point(rect.br)
                    if any(all(abs(a - b) < 0.02
                               for a, b in zip((*tl, *br), (x, y + h, x + w, y)))
                           for x, y, w, h in boards):
                        continue
                    model.add_lwpolyline([tl, point(rect.tr), br, point(rect.bl)],
                                         close=True, dxfattribs=attrs)
                elif kind == "qu":
                    quad = data[0]
                    model.add_lwpolyline([point(p) for p in (quad.ul, quad.ur, quad.lr, quad.ll)],
                                         close=True, dxfattribs=attrs)
    for text, pos, height, angle, color in texts:
        attrs = {"layer": "TEXT", "insert": pos}
        if max(color) > 40:
            attrs["true_color"] = int.from_bytes(bytes(color), "big")
        model.add_text(text, height=height, rotation=angle, dxfattribs=attrs)
    doc.saveas(path)
    return folder if images else None
