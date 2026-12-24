"""正交视图可见边：去除共面三角边，按深度裁掉被遮挡的线段。"""
import math
from statistics import median


def installation_view_sign(mesh, vertices):
    """返回从安装面指向零件本体的深度方向，供二维投影和三维安装共用。"""
    if "w_install" not in mesh:
        return 1.0
    depths = [float(vertex[2]) for vertex in vertices]
    if not depths:
        return 1.0
    low, high = min(depths), max(depths)
    install = max(low, min(high, low + float(mesh["w_install"] or 0.0)))
    delta = median(depths) - install
    if abs(delta) < 1e-8:
        delta = math.fsum(depths) / len(depths) - install
    return -1.0 if delta < 0 else 1.0


def _exterior_edges(faces, direction):
    """Use the original STEP boundary samples, including arcs and hole rims."""
    edges = set()
    for face in faces:
        for loop in (face["outer"], *face.get("holes", ())):
            points = [(x * direction, y, z * direction) for x, y, z in loop]
            for start, end in zip(points, points[1:] + points[:1]):
                if start != end:
                    edges.add(tuple(sorted((start, end))))
    return sorted(edges)


def _borders_projection(start, end, origin, step, owner):
    """A curved surface can create a silhouette between its STEP boundaries."""
    import numpy as np

    delta = end[:2] - start[:2]
    length = math.hypot(*delta)
    if length < step * .05:
        return False
    normal = np.array((-delta[1], delta[0])) / length
    samples = (start[:2] - origin) / step + np.array([.25, .5, .75])[:, None] * delta / step
    h, w = owner.shape

    def covered(points):
        x, y = np.rint(points).astype(int).T
        inside = (x >= 0) & (x < w) & (y >= 0) & (y < h)
        return inside & (owner[np.clip(y, 0, h - 1), np.clip(x, 0, w - 1)] >= 0)

    return np.count_nonzero(covered(samples + normal) ^ covered(samples - normal)) >= 2


def mesh_visible_edges(mesh, resolution=1000):
    import numpy as np
    vertices = np.array(mesh["verts"], dtype=float, copy=True)
    direction = mesh.get("preview_direction") or installation_view_sign(mesh, vertices)
    # 局部 W 可能朝向安装板，不能固定从 W 最大的一侧看。
    # 切到相反观察侧时，同时换算画面左右方向，底面仍保持朝下。
    vertices[:, 0] *= direction
    vertices[:, 2] *= direction
    triangles = []
    for face in mesh["faces"]:
        triangles.extend((int(face[0]), int(face[i]), int(face[i+1]))
                         for i in range(1, len(face)-1))
    triangles = np.asarray(triangles, dtype=int)
    if not len(triangles): return []
    points = vertices[triangles]
    normals = np.cross(points[:, 1]-points[:, 0], points[:, 2]-points[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    good = lengths > 1e-10
    triangles, points, normals = triangles[good], points[good], normals[good]/lengths[good, None]
    if not len(triangles): return []
    low, high = vertices.min(axis=0), vertices.max(axis=0)
    step = max(float(high[0]-low[0]), float(high[1]-low[1]), 1e-6)/resolution
    width, height = max(2, int(math.ceil((high[0]-low[0])/step))+1), max(2, int(math.ceil((high[1]-low[1])/step))+1)
    depth = np.full((height, width), -np.inf)
    owner = np.full((height, width), -1, dtype=np.int32)
    # 每个可投影三角面的精确平面深度，后面在线条原坐标处重新计算，避免斜面锯齿。
    planes = np.zeros((len(triangles), 3))
    projected = (points[:, :, :2] - low[:2]) / step
    p, q, r = projected[:, 0], projected[:, 1], projected[:, 2]
    determinants = (q[:, 1] - r[:, 1]) * (p[:, 0] - r[:, 0]) + (
        r[:, 0] - q[:, 0]) * (p[:, 1] - r[:, 1])
    for index, (tri, normal) in enumerate(zip(points, normals)):
        if abs(normal[2]) < 1e-10: continue
        a, b = -normal[0]/normal[2], -normal[1]/normal[2]
        c = tri[0, 2]-a*tri[0, 0]-b*tri[0, 1]
        planes[index] = (a, b, c)
        uv = projected[index]
        x0, y0 = np.maximum(0, np.floor(uv.min(axis=0)).astype(int))
        x1, y1 = np.minimum((width-1,height-1), np.ceil(uv.max(axis=0)).astype(int))
        xx, yy = np.meshgrid(np.arange(x0,x1+1),np.arange(y0,y1+1))
        p, q, r = uv
        denom = determinants[index]
        if abs(denom)<1e-12:continue
        u = ((q[1]-r[1])*(xx-r[0])+(r[0]-q[0])*(yy-r[1]))/denom
        v = ((r[1]-p[1])*(xx-r[0])+(p[0]-r[0])*(yy-r[1]))/denom
        mask = (u>=-1e-8)&(v>=-1e-8)&(u+v<=1+1e-8)
        z = a*(low[0]+xx*step)+b*(low[1]+yy*step)+c
        target = depth[y0:y1+1,x0:x1+1]
        update = mask & (z>target)
        target[update] = z[update]
        owner[y0:y1+1,x0:x1+1][update] = index
    # 焊接重复顶点，使不同三角面内的同一几何边能识别为共享边。
    canonical = [tuple(round(float(c),6) for c in vertex) for vertex in vertices]
    edges = {}
    for index, triangle in enumerate(triangles):
        for a,b in ((triangle[0],triangle[1]),(triangle[1],triangle[2]),(triangle[2],triangle[0])):
            key = tuple(sorted((canonical[a],canonical[b])))
            if key[0]==key[1]:continue
            if key not in edges:edges[key] = [int(a),int(b),[]]
            edges[key][2].append(index)
    segments = []
    crease = math.cos(math.radians(18))
    tolerance = max(1e-5,float(high[2]-low[2])*1e-5)
    exterior = mesh.get("exterior_faces")
    candidates = list(np.asarray(_exterior_edges(exterior, direction))) if exterior else []
    for a,b,adjacent in edges.values():
        ns = normals[adjacent]
        if len(adjacent)>1:
            dots = np.abs(ns @ ns[0])
            # 共面接缝始终忽略；曲面仅保留视图轮廓和明显折边。
            if np.all(dots>1-1e-7):continue
            if np.all(dots>crease) and not (ns[:,2].min()<=0<=ns[:,2].max()):continue
        p, q = vertices[a], vertices[b]
        if exterior and (len(adjacent) < 2 or ns[:, 2].min() > 0 or ns[:, 2].max() < 0
                         or not _borders_projection(p, q, low[:2], step, owner)):
            continue
        candidates.append((p, q))
    for p, q in candidates:
        distance = float(np.linalg.norm(q[:2]-p[:2]))
        if distance<step*.05:continue
        count = max(2,int(math.ceil(distance/step*1.5))+1)
        ts = np.linspace(0,1,count)
        samples = p[None,:]+ts[:,None]*(q-p)[None,:]
        uv = (samples[:, :2] - low[:2]) / step
        cells = np.floor(uv).astype(int)
        visible = np.ones(count, dtype=bool)
        # 栅格只用于查找候选面。只有采样点真的位于该三角形内，才能比较深度；
        # 用最近单像素的面直接外推，会把轮廓和倒角边切成一串虚线。
        for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
            ix = np.clip(cells[:, 0] + dx, 0, width - 1)
            iy = np.clip(cells[:, 1] + dy, 0, height - 1)
            ids = owner[iy, ix]
            indices = np.flatnonzero((ids >= 0) & visible)
            if not len(indices):
                continue
            candidates = ids[indices]
            p, q, r = projected[candidates].transpose(1, 0, 2)
            sx, sy = (uv[indices] - r).T
            denom = determinants[candidates]
            u = ((q[:, 1] - r[:, 1]) * sx + (r[:, 0] - q[:, 0]) * sy) / denom
            v = ((r[:, 1] - p[:, 1]) * sx + (p[:, 0] - r[:, 0]) * sy) / denom
            inside = (u >= -1e-8) & (v >= -1e-8) & (u + v <= 1 + 1e-8)
            coeff = planes[candidates]
            surface = coeff[:, 0] * samples[indices, 0] + coeff[:, 1] * samples[indices, 1] + coeff[:, 2]
            visible[indices[inside & (surface > samples[indices, 2] + tolerance)]] = False
        # 单个采样点的间断小于视图分辨率，防止连续边在采样格边缘出现细碎缺口。
        visible[1:-1] |= visible[:-2] & visible[2:]
        start = None
        for i,shown in enumerate(visible):
            if shown and start is None:start = i
            if start is not None and (not shown or i==count-1):
                end = i if shown else i-1
                if end>start:
                    u,v = samples[start],samples[end]
                    segments.append((float(u[0]-low[0]),float(u[1]-low[1]),
                                     float(v[0]-low[0]),float(v[1]-low[1])))
                start = None
    # 不同深度的边可能投影到同一条线上，合并重合部分，避免重复描线。
    groups = {}
    for x1,y1,x2,y2 in segments:
        length = math.hypot(x2-x1,y2-y1)
        if length < 1e-10:continue
        ux,uy = (x2-x1)/length,(y2-y1)/length
        if ux < -1e-9 or (abs(ux)<1e-9 and uy<0):ux,uy = -ux,-uy
        offset = -uy*x1+ux*y1
        key = (round(ux,6),round(uy,6),round(offset,5))
        if key not in groups:groups[key] = (ux,uy,offset,[])
        groups[key][3].append(sorted((ux*x1+uy*y1,ux*x2+uy*y2)))
    merged = []
    for ux,uy,offset,intervals in groups.values():
        spans = []
        for start,end in sorted(intervals):
            if spans and start<=spans[-1][1]+step*.1:
                spans[-1][1] = max(spans[-1][1],end)
            else:spans.append([start,end])
        for start,end in spans:
            merged.append((ux*start-uy*offset,uy*start+ux*offset,
                           ux*end-uy*offset,uy*end+ux*offset))
    return merged
