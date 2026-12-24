"""Editable drawings stored as DXF entities plus an embedded canvas snapshot."""
import copy
import io
import json
import os
from pathlib import Path
import tempfile

from PySide6.QtWidgets import QMessageBox

from .gallery import gallery

_KEY = "ORANGE_CIRCUIT_DRAWING_V1"


def drawing_state(doc):
    record = doc.rootdict.get(_KEY)
    if record is None or record.dxftype() != "XRECORD":
        return None
    try:
        state = json.loads("".join(tag.value for tag in record.tags if tag.code == 1))
        if (isinstance(state, dict) and state.get("kind") in ("hole", "drawing")
                and isinstance(state.get("shapes"), list) and isinstance(state.get("dims"), list)):
            return state
    except (ValueError, TypeError):
        pass


def load_graphic(path, factor):
    """Keep native drawing primitives and accept open paths from other CAD files."""
    import ezdxf
    from ezdxf.disassemble import recursive_decompose
    from ezdxf.path import make_path

    doc = ezdxf.readfile(path)
    state = drawing_state(doc)
    if state:
        return state["shapes"], state["dims"]

    def point(p):
        return (p.x * factor, -p.y * factor)

    shapes, dims = [], []
    for entity in recursive_decompose(doc.modelspace()):
        kind = entity.dxftype()
        if kind == "CIRCLE":
            x, y = point(entity.ocs().to_wcs(entity.dxf.center))
            shapes.append(dict(type="circle", cx=x, cy=y, r=entity.dxf.radius * factor))
        elif kind in ("TEXT", "MTEXT", "ATTRIB"):
            dims.append(dict(kind="text", text=entity.plain_text(), pt=point(entity.dxf.insert)))
        elif kind in ("LINE", "LWPOLYLINE", "POLYLINE", "ARC", "ELLIPSE", "SPLINE"):
            curve = make_path(entity)
            pts = [point(p) for p in curve.flattening(0.02 / factor)]
            if len(pts) >= 2:
                closed = curve.is_closed and len(pts) > 2
                shapes.append(dict(type="poly", pts=pts[:-1] if closed else pts, closed=closed))
    return shapes, dims


def make_doc(dialog, kind):
    import ezdxf
    from .custom_hole_dialog import shape_points

    canvas = dialog.canvas
    doc = ezdxf.new("R2010", units=ezdxf.units.MM)
    model = doc.modelspace()
    for shape in canvas.shapes:
        if shape["type"] == "circle":
            model.add_circle((shape["cx"], -shape["cy"]), shape["r"])
        else:
            points, closed = shape_points(shape)
            model.add_lwpolyline([(x, -y) for x, y in points], close=closed)
    doc.layers.add("ANNOTATIONS")
    attrs = {"layer": "ANNOTATIONS"}
    for dim in canvas.dims:
        a, b, extensions, pos = canvas.dim_layout(dim)
        for start, end in [(a, b), *extensions]:
            if tuple(start) != tuple(end):
                model.add_line((start[0], -start[1]), (end[0], -end[1]), dxfattribs=attrs)
        dx, dy = dim.get("text_off") or (0, 0)
        text = canvas.dim_text(dim)
        if text:
            style = dim.get("style") or canvas.dim_style
            height = float(style.get("size") or 9) * 25.4 / 72
            model.add_mtext(text, dxfattribs=dict(attrs, char_height=height)).set_location(
                (pos[0] + dx, -pos[1] - dy), attachment_point=5)
    state = json.dumps(dict(kind=kind, name=dialog.result_name, shapes=canvas.shapes,
                            dims=canvas.dims, style=canvas.dim_style))
    doc.rootdict.add_xrecord(_KEY).extend((1, state[i:i+200]) for i in range(0, len(state), 200))
    return doc


def encoded(doc):
    stream = io.StringIO()
    doc.write(stream)
    return stream.getvalue().encode("utf-8")


def save_new(dialog, kind):
    return gallery().save_manual(dialog.result_name, encoded(make_doc(dialog, kind)))


def edit_drawing(parent, *, path=None, state=None):
    """Gallery edits replace a file. Component edits return independent DXF data."""
    import ezdxf
    from .custom_hole_dialog import CustomHoleDialog
    from .dxf_symbol import read_dxf

    try:
        if path:
            state = drawing_state(ezdxf.readfile(path))
            if not state:
                return False
        kind = state["kind"] if state else "drawing"
        hole = kind == "hole"
        name = Path(path).stem if path else (state or {}).get("name", "手绘图形")
        dlg = CustomHoleDialog(None, parent, name=name, save_template=False,
                               title="编辑手绘孔位" if hole else "绘图",
                               name_label="图形名称", outline_target="hole" if hole else "drawing")
        if path:
            dlg.ed_name.setReadOnly(True)
        if state:
            snapshot = copy.deepcopy(state)
            dlg.canvas.shapes = snapshot["shapes"]
            dlg.canvas.dims = snapshot["dims"]
            dlg.canvas.dim_style.update(snapshot.get("style", {}))
            dlg.canvas.keep_all_contours = True
            dlg._set_tool("select")
        if not dlg.exec():
            return None
        doc = make_doc(dlg, kind)
        if path:
            with tempfile.NamedTemporaryFile(dir=Path(path).parent, delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                tmp_path.write_bytes(encoded(doc))
                os.replace(tmp_path, path)
            finally:
                tmp_path.unlink(missing_ok=True)
            return True
        data = read_dxf(doc=doc)
        if not state:
            gallery().save_manual(dlg.result_name, encoded(doc))
        return data
    except Exception as exc:
        QMessageBox.warning(parent, "手动绘制 DXF", str(exc))
