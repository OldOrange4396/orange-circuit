"""Preserve CAD solids independently of the cabinet preview mesh."""

import base64
import gzip
import io
from itertools import permutations, product
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Lock

import numpy as np
from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_GTransform, BRepBuilderAPI_Transform
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepTools import BRepTools
from OCP.gp import gp_GTrsf, gp_Trsf
from OCP.Interface import Interface_Static
from OCP.STEPControl import (STEPControl_AsIs, STEPControl_ManifoldSolidBrep,
                             STEPControl_Reader, STEPControl_Writer)
from OCP.TopAbs import TopAbs_FACE, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS_Compound, TopoDS_Shape
from OCP.TopTools import TopTools_FormatVersion

from .cabinet_step import write_cabinet_step
from .step_io import attached_faces, parse_step_bytes


_STEP_LOCK = Lock()


def _entities(shape, kind, avoid=None):
    explorer = (TopExp_Explorer(shape, kind) if avoid is None
                else TopExp_Explorer(shape, kind, avoid))
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def _read_step(data):
    reader = STEPControl_Reader()
    if reader.ReadStream("model.stp", io.BytesIO(data)).value != 1 or not reader.TransferRoots():
        raise ValueError("CAD 内核无法读取 STEP 几何。")
    return reader.OneShape()


def _is_solid_geometry(shape):
    return (not shape.IsNull() and any(_entities(shape, TopAbs_SOLID))
            and not any(_entities(shape, TopAbs_FACE, TopAbs_SOLID))
            and BRepCheck_Analyzer(shape).IsValid())


def capture_step_solid(data):
    """Store exact B-rep geometry without copying the source file or mesh."""
    with _STEP_LOCK:
        shape = _read_step(data)
    if not _is_solid_geometry(shape):
        return None
    stream = io.BytesIO()
    BRepTools.Write_s(shape, stream, False, False,
                      TopTools_FormatVersion.TopTools_FormatVersion_CURRENT)
    return base64.b64encode(gzip.compress(stream.getvalue(), mtime=0)).decode("ascii")


def _read_cached_solid(encoded):
    data = gzip.decompress(base64.b64decode(encoded, validate=True))
    shape = TopoDS_Shape()
    BRepTools.Read_s(shape, io.BytesIO(data), BRep_Builder())
    if shape.IsNull():
        raise ValueError("无法读取保存的 CAD 实体。")
    return shape


def _legacy_frame(data, mesh):
    """Accept a library match only when its actual geometry matches the old mesh."""
    faces = attached_faces(parse_step_bytes(data, exterior_only=True))
    source = np.unique(np.round([p for face in faces for p in face["poly"]], 5), axis=0)
    target = np.asarray(mesh.get("verts"), dtype=float)
    if len(source) < 4 or len(target) < 4:
        return None
    source = source[np.linspace(0, len(source) - 1, min(768, len(source)), dtype=int)]
    lo, hi = target.min(axis=0), target.max(axis=0)
    # Use the complete preview bounds. Sampling is only for matching the detail.
    points = np.asarray([p for face in faces for p in face["poly"]])
    limits = (points.min(axis=0), points.max(axis=0))
    best = None
    for axes in permutations(range(3)):
        if np.max(np.abs((limits[1] - limits[0])[list(axes)] - (hi - lo))) > 0.15:
            continue
        for signs in product((-1, 1), repeat=3):
            basis = np.eye(3)[list(axes)] * np.asarray(signs)[:, None]
            if np.linalg.det(basis) < 0:
                continue
            offset = lo - np.minimum(limits[0] @ basis.T, limits[1] @ basis.T)
            placed = source @ basis.T + offset
            distances = [
                np.linalg.norm(block[:, None, :] - target[None, :, :], axis=2).min(axis=1)
                for block in np.array_split(placed, 24)]
            score = np.quantile(np.concatenate(distances), 0.8)
            if best is None or score < best[0]:
                best = score, basis, offset
    if best is not None and best[0] <= 0.15:
        return best[1], best[2]
    return None


def _move_shape(shape, linear, translation):
    matrix = np.column_stack((linear, translation))
    if np.allclose(linear.T @ linear, np.eye(3), atol=1e-7):
        transform = gp_Trsf()
        transform.SetValues(*matrix.ravel().tolist())
        return BRepBuilderAPI_Transform(shape, transform, True).Shape()
    transform = gp_GTrsf()
    for row in range(3):
        for col in range(4):
            transform.SetValue(row + 1, col + 1, float(matrix[row, col]))
    return BRepBuilderAPI_GTransform(shape, transform, True).Shape()


def export_solids(path, surfaces, instances, sources, name=None):
    """Write a single-root AP203 model, using exact solids when available."""
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    done = set()
    legacy = {}
    for body, mesh, origin, axes, filename in instances:
        try:
            if mesh.get("cad_solid") and mesh.get("cad_frame"):
                shape = _read_cached_solid(mesh["cad_solid"])
                basis, minimum = mesh["cad_frame"]
                offset = -np.asarray(minimum)
            else:
                key = id(mesh), filename
                if key not in legacy:
                    legacy[key] = None
                    for candidate in sources.get(Path(filename).stem.casefold(), ()):
                        try:
                            data = candidate.read_bytes()
                            frame = _legacy_frame(data, mesh)
                            if frame is None:
                                continue
                            with _STEP_LOCK:
                                candidate_shape = _read_step(data)
                            if _is_solid_geometry(candidate_shape):
                                legacy[key] = candidate_shape, *frame
                                break
                        except (OSError, ValueError, RuntimeError):
                            continue
                match = legacy[key]
                if match is None:
                    continue
                shape, basis, offset = match
            linear = np.asarray(axes).T
            world = _move_shape(shape, linear @ basis, np.asarray(origin) + linear @ offset)
            if not _is_solid_geometry(world):
                continue
            builder.Add(compound, world)
            done.add(body)
        except (OSError, EOFError, ValueError, RuntimeError):
            continue

    remaining = [surface for surface in surfaces if surface[4] not in done]
    if remaining:
        with TemporaryDirectory() as folder:
            temporary = Path(folder) / "layout.stp"
            write_cabinet_step(temporary, remaining, name)
            data = temporary.read_bytes()
        with _STEP_LOCK:
            builder.Add(compound, _read_step(data))

    has_surfaces = any(_entities(compound, TopAbs_FACE, TopAbs_SOLID))
    if any(not BRepCheck_Analyzer(solid).IsValid()
           for solid in _entities(compound, TopAbs_SOLID)):
        raise ValueError("柜内布局中存在无效实体，无法生成可用的 STEP。")
    out = io.BytesIO()
    with _STEP_LOCK:
        writer = STEPControl_Writer()
        Interface_Static.SetCVal_s("write.step.schema", "AP203")
        Interface_Static.SetIVal_s("write.step.assembly", 0)
        mode = STEPControl_AsIs if has_surfaces else STEPControl_ManifoldSolidBrep
        if writer.Transfer(compound, mode).value != 1 or writer.WriteStream(out).value != 1:
            raise ValueError("CAD 内核无法导出柜内布局 STEP。")
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(out.getvalue())
    backup = Path(temp.name)
    try:
        backup.replace(path)
    finally:
        backup.unlink(missing_ok=True)
    return sum(1 for _ in _entities(compound, TopAbs_FACE)), len(instances) - len(done), has_surfaces
