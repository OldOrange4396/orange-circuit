"""Orthographic depth buffering for opaque cabinet geometry."""

import math

import numpy as np


def _sample_batches(counts, active):
    """Expand per-primitive samples in bounded batches."""
    ends = np.cumsum(counts[active])
    first = 0
    while first < len(active):
        limit = (ends[first - 1] if first else 0) + 120_000
        last = max(first + 1, np.searchsorted(ends, limit, side="right"))
        group = active[first:last]
        first = last
        n = counts[group]
        ids = np.repeat(group, n)
        yield ids, np.arange(len(ids)) - np.repeat(np.cumsum(n) - n, n)


class CabinetDepthBuffer:
    def __init__(self, width, height, background, *, track_faces=False):
        self.width, self.height = int(width), int(height)
        self._x_centers = np.arange(self.width) + 0.5
        self._y_centers = np.arange(self.height) + 0.5
        self.depth = np.full((self.height, self.width), np.inf, dtype=np.float32)
        self.pixels = np.empty((self.height, self.width, 3), dtype=np.uint8)
        self.pixels[:] = background
        self.faces = (np.full((self.height, self.width), -1, dtype=np.int32)
                      if track_faces else None)

    def fill(self, loops, plane, color, *, face=-1):
        if plane is None:
            return
        outer = loops[0]
        left = max(0, math.floor(min(p[0] for p in outer)))
        right = min(self.width, math.ceil(max(p[0] for p in outer)))
        top = max(0, math.floor(min(p[1] for p in outer)))
        bottom = min(self.height, math.ceil(max(p[1] for p in outer)))
        if left >= right or top >= bottom:
            return
        # An odd number of outline crossings covers a pixel. Hole loops use the same rule.
        parity = np.zeros((bottom - top, right - left + 1), dtype=bool)
        for loop in loops:
            for a, b in zip(loop, (*loop[1:], loop[0])):
                if a[1] == b[1]:
                    continue
                first = max(top, math.ceil(min(a[1], b[1]) - 0.5))
                last = min(bottom, math.ceil(max(a[1], b[1]) - 0.5))
                if first >= last:
                    continue
                slope = (b[0] - a[0]) / (b[1] - a[1])
                if last - first <= 2:
                    for row in range(first, last):
                        x = a[0] + (row + 0.5 - a[1]) * slope
                        column = min(right, max(left, math.ceil(x - 0.5)))
                        parity[row - top, column - left] ^= True
                    continue
                xs = a[0] + (self._y_centers[first:last] - a[1]) * slope
                columns = np.ceil(xs - 0.5).astype(int).clip(left, right)
                parity[np.arange(first - top, last - top), columns - left] ^= True
        inside = np.bitwise_xor.accumulate(parity, axis=1)[:, :-1]
        ax, ay, z = plane
        surface = (ax * self._x_centers[left:right]
                   + ay * self._y_centers[top:bottom, None] + z)
        depth = self.depth[top:bottom, left:right]
        visible = inside & (surface < depth)
        depth[visible] = surface[visible]
        self.pixels[top:bottom, left:right][visible] = color
        if self.faces is not None:
            self.faces[top:bottom, left:right][visible] = face

    def fill_face_triangles(self, triangles, face_ids, *, hardware=False):
        """Rasterize tessellated faces and store their visible face IDs."""
        if hardware and self.faces is not None and len(triangles) >= 512:
            from .cabinet_gpu import rasterize
            if rasterize(self, triangles, face_ids):
                return
        xy = triangles[:, :, :2]
        low = np.maximum(0, np.floor(xy.min(axis=1))).astype(int)
        high = np.minimum((self.width, self.height), np.ceil(xy.max(axis=1))).astype(int)
        sizes = np.maximum(high - low, 0)
        a, b, c = triangles.transpose(1, 0, 2)
        ab, ac = b - a, c - a
        det = ab[:, 0] * ac[:, 1] - ab[:, 1] * ac[:, 0]
        counts = sizes[:, 0] * sizes[:, 1]
        active = np.flatnonzero((counts > 0) & (np.abs(det) > 1e-9))
        depth_buffer = self.depth.ravel()
        owners = self.faces.ravel()
        for ids, offset in _sample_batches(counts, active):
            x = low[ids, 0] + offset % sizes[ids, 0]
            y = low[ids, 1] + offset // sizes[ids, 0]
            dx, dy = x + 0.5 - a[ids, 0], y + 0.5 - a[ids, 1]
            u = (dx * ac[ids, 1] - dy * ac[ids, 0]) / det[ids]
            v = (ab[ids, 0] * dy - ab[ids, 1] * dx) / det[ids]
            inside = (u >= -1e-8) & (v >= -1e-8) & (u + v <= 1 + 1e-8)
            ids, u, v = ids[inside], u[inside], v[inside]
            pixels = (y * self.width + x)[inside]
            depth = (a[ids, 2] + u * ab[ids, 2] + v * ac[ids, 2]).astype(self.depth.dtype)
            closer = depth < depth_buffer[pixels]
            pixels, depth, ids = pixels[closer], depth[closer], ids[closer]
            np.minimum.at(depth_buffer, pixels, depth)
            visible = depth == depth_buffer[pixels]
            owners[pixels[visible]] = face_ids[ids[visible]]

    def stroke_mesh_contours(self, owners, normals, scale):
        """Ink only visible silhouettes, part boundaries and sharp creases."""
        # Compare neighbouring visible faces. Never draw the diagonal between
        # coplanar triangles or an edge hidden behind a closer cabinet panel.
        for axis in (0, 1):
            ids = self.faces.swapaxes(0, axis)
            depth = self.depth.swapaxes(0, axis)
            pixels = self.pixels.swapaxes(0, axis)
            y, x = np.nonzero(ids[:-1] != ids[1:])
            a, b = ids[y, x], ids[y + 1, x]
            za, zb = depth[y, x], depth[y + 1, x]
            near = za <= zb
            visible = np.where(near, a, b) >= 0
            outline = visible & ((a < 0) | (b < 0) | (owners[a] != owners[b]))
            row = y + (~near)
            pixels[row[outline], x[outline]] = (12, 14, 16)
            inner = np.flatnonzero(visible & ~outline)
            dot = np.einsum("ij,ij->i", normals[a[inner]], normals[b[inner]])
            crease = inner[(np.abs(dot) < 0.60) |
                           (np.abs(za[inner] - zb[inner]) * scale > 4.0)]
            pixels[row[crease], x[crease]] = (58, 65, 70)

    def stroke_face_edges(self, segments, color, tolerance):
        """Draw visible outline samples in batches, keeping depth tests per pixel."""
        a, b = segments.transpose(1, 0, 2)
        delta = b - a
        start, stop = np.zeros(len(a)), np.ones(len(a))
        for axis, size in ((0, self.width), (1, self.height)):
            step = delta[:, axis]
            parallel = step == 0
            stop[parallel & ((a[:, axis] < 0) | (a[:, axis] >= size))] = -1
            near = np.divide(-a[:, axis], step, out=np.zeros(len(a)), where=~parallel)
            far = np.divide(size - a[:, axis], step, out=np.ones(len(a)), where=~parallel)
            start = np.maximum(start, np.minimum(near, far))
            stop = np.minimum(stop, np.maximum(near, far))
        length = np.abs(delta[:, :2]).max(axis=1)
        count = np.maximum(3, np.ceil(length * np.maximum(0, stop - start) * 2).astype(int) + 1)
        active = np.flatnonzero(start <= stop)
        for ids, offset in _sample_batches(count, active):
            t = start[ids] + (stop[ids] - start[ids]) * offset / (count[ids] - 1)
            samples = a[ids] + delta[ids] * t[:, None]
            x = np.clip(np.floor(samples[:, 0]).astype(int), 0, self.width - 1)
            y = np.clip(np.floor(samples[:, 1]).astype(int), 0, self.height - 1)
            visible = samples[:, 2] <= self.depth[y, x] + tolerance
            self.pixels[y[visible], x[visible]] = color

    def stroke(self, loop, color, tolerance):
        for a, b in zip(loop, (*loop[1:], loop[0])):
            length = max(abs(b[0] - a[0]), abs(b[1] - a[1]))
            if length <= 1:
                for t in (0.0, 0.5, 1.0):
                    x = math.floor(a[0] + (b[0] - a[0]) * t)
                    y = math.floor(a[1] + (b[1] - a[1]) * t)
                    z = a[2] + (b[2] - a[2]) * t
                    if (0 <= x < self.width and 0 <= y < self.height
                            and z <= self.depth[y, x] + tolerance):
                        self.pixels[y, x] = color
                continue
            # Clamp the sampled interval to the viewport before allocating it.
            start, end = 0.0, 1.0
            for axis, size in ((0, self.width), (1, self.height)):
                delta = b[axis] - a[axis]
                if not delta:
                    if not 0 <= a[axis] < size:
                        end = -1
                    continue
                t0, t1 = sorted((-a[axis] / delta, (size - a[axis]) / delta))
                start, end = max(start, t0), min(end, t1)
            if start > end:
                continue
            t = np.linspace(start, end, max(2, math.ceil(length * (end - start) * 2) + 1))
            x = np.clip(np.floor(a[0] + (b[0] - a[0]) * t).astype(int), 0, self.width - 1)
            y = np.clip(np.floor(a[1] + (b[1] - a[1]) * t).astype(int), 0, self.height - 1)
            z = a[2] + (b[2] - a[2]) * t
            visible = z <= self.depth[y, x] + tolerance
            self.pixels[y[visible], x[visible]] = color

    def occluded(self, x, y, depth):
        return (0 <= x < self.width and 0 <= y < self.height
                and self.depth[int(y), int(x)] < depth - 0.5)
