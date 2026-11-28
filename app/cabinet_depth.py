"""Orthographic depth buffering for opaque cabinet geometry."""

import math

import numpy as np


class CabinetDepthBuffer:
    def __init__(self, width, height, background):
        self.width, self.height = int(width), int(height)
        self.depth = np.full((self.height, self.width), np.inf, dtype=np.float32)
        self.pixels = np.empty((self.height, self.width, 3), dtype=np.uint8)
        self.pixels[:] = background

    def fill(self, loops, plane, color):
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
                rows = np.arange(first, last)
                xs = a[0] + (rows + 0.5 - a[1]) * slope
                columns = np.clip(np.ceil(xs - 0.5).astype(int), left, right)
                parity[rows - top, columns - left] ^= True
        inside = np.bitwise_xor.accumulate(parity, axis=1)[:, :-1]
        ax, ay, z = plane
        surface = (ax * (np.arange(left, right) + 0.5)
                   + ay * (np.arange(top, bottom)[:, None] + 0.5) + z)
        depth = self.depth[top:bottom, left:right]
        visible = inside & (surface < depth)
        depth[visible] = surface[visible]
        self.pixels[top:bottom, left:right][visible] = color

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
