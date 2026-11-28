"""Write cabinet scene geometry as STEP AP214 solids and surface models."""

from collections import defaultdict
import math
from pathlib import Path
import time

from .step_io import _cross, _dot, _face_tris, _newell, _norm, _sub


_STEP_TOLERANCE = 1e-5


def _string(value):
    return "'" + "".join(
        ch.replace("'", "''") if 32 <= ord(ch) < 127 and ch != "\\"
        else "\\X2\\" + ch.encode("utf-16-be").hex().upper() + "\\X0\\"
        for ch in str(value)) + "'"


def _real(value):
    return f"{value:.9f}".rstrip("0")


def _clean_loop(loop, *, allow_repeated=False):
    points = []
    for point in loop:
        point = tuple(round(float(value), 7) for value in point)
        if all(math.isfinite(value) for value in point) and (not points or points[-1] != point):
            points.append(point)
    if len(points) > 1 and points[0] == points[-1]:
        points.pop()
    count = len(set(points))
    return points if count >= 3 and (allow_repeated or len(points) == count) else []


def _has_area(loop):
    origin = loop[0]
    edges = [_sub(b, a) for a, b in zip(loop, loop[1:] + loop[:1])]
    lengths = [math.hypot(*edge) for edge in edges]
    area_vector = [0.0, 0.0, 0.0]
    for a, b in zip(loop[1:], loop[2:]):
        for axis, value in enumerate(_cross(_sub(a, origin), _sub(b, origin))):
            area_vector[axis] += value
    return (min(lengths) > _STEP_TOLERANCE
            and math.hypot(*area_vector) > max(lengths) * _STEP_TOLERANCE)


def _planar_faces(surfaces):
    for outer, holes, color, curved, *body in surfaces:
        body = body[0] if body else None
        outer = _clean_loop(outer, allow_repeated=curved)
        if not outer:
            continue
        normal = _newell(outer)
        if not curved and not _has_area(outer):
            continue
        holes = [loop for hole in holes if (loop := _clean_loop(hole)) and _has_area(loop)]
        if curved or any(abs(_dot(_sub(point, outer[0]), normal)) > 1e-5
                         for loop in (outer, *holes) for point in loop):
            for tri in _face_tris(outer, normal, holes=holes, detail=True):
                tri = _clean_loop(tri)
                if tri and _has_area(tri):
                    yield (tri,), _newell(tri), color, body
            continue
        for i, loop in enumerate(holes):
            if _dot(_newell(loop), normal) > 0:
                holes[i] = loop[::-1]
        yield (outer, *holes), normal, color, body


def _component_volume(faces, component, reversed_faces):
    origin = faces[component[0]][0][0][0]
    volume = 0.0
    for index in component:
        face_volume = 0.0
        for loop in faces[index][0]:
            first = _sub(loop[0], origin)
            for a, b in zip(loop[1:], loop[2:]):
                face_volume += _dot(first, _cross(_sub(a, origin), _sub(b, origin)))
        volume += -face_volume if reversed_faces[index] else face_volume
    return volume / 6.0


def write_cabinet_step(path, surfaces, name=None):
    """Write connected face groups, with shared vertices, edges and inner bounds."""
    path = Path(path)
    name = _string(name or path.stem)
    entities = []

    def add(value):
        ref = f"#{len(entities) + 1}"
        entities.append(f"{ref}={value};")
        return ref

    def direction(vector):
        return add(f"DIRECTION('',({','.join(map(_real, vector))}))")

    faces = list(_planar_faces(surfaces))
    if not faces:
        raise ValueError("场景里没有可导出的面片。")
    edges_to_faces = defaultdict(list)
    for i, (loops, _, _, body) in enumerate(faces):
        for loop in loops:
            for a, b in zip(loop, loop[1:] + loop[:1]):
                edges_to_faces[(body, *sorted((a, b)))].append((i, a < b))
    neighbors = [[] for _ in faces]
    for refs in edges_to_faces.values():
        if len(refs) == 2:
            (a, direction_a), (b, direction_b) = refs
            flip = direction_a == direction_b
            neighbors[a].append((b, flip))
            neighbors[b].append((a, flip))

    app = add("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
    add(f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,{app})")
    product_context = add(f"PRODUCT_CONTEXT('',{app},'mechanical')")
    product = add(f"PRODUCT({name},{name},'',({product_context}))")
    formation = add(f"PRODUCT_DEFINITION_FORMATION('','',{product})")
    definition_context = add(f"PRODUCT_DEFINITION_CONTEXT('part definition',{app},'design')")
    definition = add(f"PRODUCT_DEFINITION('design','',{formation},{definition_context})")
    shape = add(f"PRODUCT_DEFINITION_SHAPE('','',{definition})")
    length = add("(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.))")
    angle = add("(NAMED_UNIT(*) PLANE_ANGLE_UNIT() SI_UNIT($,.RADIAN.))")
    solid_angle = add("(NAMED_UNIT(*) SI_UNIT($,.STERADIAN.) SOLID_ANGLE_UNIT())")
    tolerance = add(f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(0.00001),{length},'','')")
    context = add(f"(GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT(({tolerance})) "
                  f"GLOBAL_UNIT_ASSIGNED_CONTEXT(({length},{angle},{solid_angle})) "
                  "REPRESENTATION_CONTEXT('',''))")

    points = {}
    styles = {}
    styled_faces = []

    def vertex(coords):
        if coords not in points:
            point = add(f"CARTESIAN_POINT('',({','.join(map(_real, coords))}))")
            points[coords] = (point, add(f"VERTEX_POINT('',{point})"))
        return points[coords]

    def style(color):
        if color not in styles:
            rgb = ",".join(_real(channel / 255) for channel in color)
            ref = add(f"COLOUR_RGB('',{rgb})")
            ref = add(f"FILL_AREA_STYLE_COLOUR('',{ref})")
            ref = add(f"FILL_AREA_STYLE('',({ref}))")
            ref = add(f"SURFACE_STYLE_FILL_AREA({ref})")
            ref = add(f"SURFACE_SIDE_STYLE('',({ref}))")
            ref = add(f"SURFACE_STYLE_USAGE(.BOTH.,{ref})")
            styles[color] = add(f"PRESENTATION_STYLE_ASSIGNMENT(({ref}))")
        return styles[color]

    surface_models = []
    solids = []
    reversed_faces = {}

    def shared_edge(refs):
        return len(refs) == 2 and (
            refs[0][1] ^ reversed_faces[refs[0][0]]
            != refs[1][1] ^ reversed_faces[refs[1][0]])

    for i in range(len(faces)):
        if i in reversed_faces:
            continue
        stack = [i]
        reversed_faces[i] = False
        component = []
        while stack:
            index = stack.pop()
            component.append(index)
            for j, flip in neighbors[index]:
                if j not in reversed_faces:
                    reversed_faces[j] = reversed_faces[index] ^ flip
                    stack.append(j)
        body = faces[i][3]
        closed = all(shared_edge(edges_to_faces[(body, *sorted((a, b)))])
                     for index in component for loop in faces[index][0]
                     for a, b in zip(loop, loop[1:] + loop[:1]))
        if closed:
            volume = _component_volume(faces, component, reversed_faces)
            closed = abs(volume) > _STEP_TOLERANCE ** 3
            if closed and volume < 0:
                for index in component:
                    reversed_faces[index] = not reversed_faces[index]
        edge_curves = {}
        face_refs = []
        for index in component:
            loops, normal, color, _ = faces[index]
            if reversed_faces[index]:
                loops = tuple(loop[::-1] for loop in loops)
                normal = tuple(-value for value in normal)
            bounds = []
            for j, loop in enumerate(loops):
                oriented = []
                for a, b in zip(loop, loop[1:] + loop[:1]):
                    u, v = sorted((a, b))
                    key = (u, v)
                    if not shared_edge(edges_to_faces[(body, u, v)]):
                        key = (u, v, index)
                    if key not in edge_curves:
                        origin, start = vertex(u)
                        _, end = vertex(v)
                        axis = direction(_norm(_sub(v, u)))
                        vector = add(f"VECTOR('',{axis},1.)")
                        line = add(f"LINE('',{origin},{vector})")
                        edge_curves[key] = add(f"EDGE_CURVE('',{start},{end},{line},.T.)")
                    sense = ".T." if a < b else ".F."
                    oriented.append(add(f"ORIENTED_EDGE('',*,*,{edge_curves[key]},{sense})"))
                boundary = add(f"EDGE_LOOP('',({','.join(oriented)}))")
                kind = "FACE_OUTER_BOUND" if j == 0 else "FACE_BOUND"
                bounds.append(add(f"{kind}('',{boundary},.T.)"))
            origin, _ = vertex(loops[0][0])
            axis = direction(normal)
            ref = direction(_norm(_cross(normal, (1, 0, 0) if abs(normal[0]) < 0.9 else (0, 1, 0))))
            placement = add(f"AXIS2_PLACEMENT_3D('',{origin},{axis},{ref})")
            plane = add(f"PLANE('',{placement})")
            face = add(f"ADVANCED_FACE('',({','.join(bounds)}),{plane},.T.)")
            face_refs.append(face)
            if color is not None:
                styled_faces.append(add(f"STYLED_ITEM('',({style(color)}),{face})"))
        shell_type = "CLOSED_SHELL" if closed else "OPEN_SHELL"
        shell = add(f"{shell_type}('',({','.join(face_refs)}))")
        if closed:
            solids.append(add(f"MANIFOLD_SOLID_BREP('',{shell})"))
        else:
            surface_models.append(add(f"SHELL_BASED_SURFACE_MODEL('',({shell}))"))

    origin, _ = vertex((0., 0., 0.))
    axis = direction((0., 0., 1.))
    ref = direction((1., 0., 0.))
    placement = add(f"AXIS2_PLACEMENT_3D('',{origin},{axis},{ref})")
    representations = []
    if solids:
        items = ','.join([placement, *solids])
        representations.append(add(f"ADVANCED_BREP_SHAPE_REPRESENTATION('',({items}),{context})"))
    if surface_models:
        items = ','.join([placement, *surface_models])
        representations.append(add(f"MANIFOLD_SURFACE_SHAPE_REPRESENTATION('',({items}),{context})"))
    representation = representations[0]
    if len(representations) > 1:
        representation = add(f"SHAPE_REPRESENTATION('',({placement}),{context})")
        for child in representations:
            add(f"SHAPE_REPRESENTATION_RELATIONSHIP('','',{representation},{child})")
    add(f"SHAPE_DEFINITION_REPRESENTATION({shape},{representation})")
    if styled_faces:
        add(f"MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION('',"
            f"({','.join(styled_faces)}),{context})")
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    header = ("ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('Cabinet layout'),'2;1');\n"
              f"FILE_NAME({_string(path.name)},'{stamp}',(''),(''),'OrangeCircuit','','');\n"
              "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n")
    path.write_text(header + "\n".join(entities) + "\nENDSEC;\nEND-ISO-10303-21;\n", encoding="ascii")
    return len(faces)
