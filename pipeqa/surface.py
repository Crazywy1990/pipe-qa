"""TIN surface with a bucket-grid index for fast elevation lookups."""
from __future__ import annotations

import math

Tri = tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]


class TinSurface:
    def __init__(self, name: str, triangles: list[Tri], point_count: int):
        self.name = name
        self.triangles = triangles
        self.point_count = point_count
        xs = [p[0] for t in triangles for p in t]
        ys = [p[1] for t in triangles for p in t]
        self.xmin, self.xmax, self.ymin, self.ymax = min(xs), max(xs), min(ys), max(ys)
        # ~4 triangles per cell on average
        n_cells = max(1, len(triangles) // 4)
        span = max(self.xmax - self.xmin, self.ymax - self.ymin, 1e-9)
        self.cell = max(span / math.sqrt(n_cells), 1e-6)
        self.grid: dict[tuple[int, int], list[int]] = {}
        for idx, t in enumerate(triangles):
            tx = [p[0] for p in t]
            ty = [p[1] for p in t]
            for i in range(self._ix(min(tx)), self._ix(max(tx)) + 1):
                for j in range(self._iy(min(ty)), self._iy(max(ty)) + 1):
                    self.grid.setdefault((i, j), []).append(idx)

    @property
    def triangle_count(self) -> int:
        return len(self.triangles)

    def _ix(self, x: float) -> int:
        return int((x - self.xmin) // self.cell)

    def _iy(self, y: float) -> int:
        return int((y - self.ymin) // self.cell)

    def crossings(self, x0: float, y0: float, x1: float, y1: float) -> list[float]:
        """Parameters t in [0, 1] where segment (x0,y0)-(x1,y1) crosses a triangle edge.

        The surface is planar inside each triangle, so ground elevation (and pipe
        cover, since the crown is linear too) is linear between consecutive
        crossings. Checking cover at these points plus the two ends gives the
        exact minimum along the pipe.
        """
        dx, dy = x1 - x0, y1 - y0
        seen: set[int] = set()
        ts: set[float] = {0.0, 1.0}
        for i in range(self._ix(min(x0, x1)), self._ix(max(x0, x1)) + 1):
            for j in range(self._iy(min(y0, y1)), self._iy(max(y0, y1)) + 1):
                for idx in self.grid.get((i, j), ()):
                    if idx in seen:
                        continue
                    seen.add(idx)
                    tri = self.triangles[idx]
                    for k in range(3):
                        (ax, ay, _), (bx, by, _) = tri[k], tri[(k + 1) % 3]
                        ex, ey = bx - ax, by - ay
                        den = dx * ey - dy * ex
                        if abs(den) < 1e-12:
                            continue
                        t = ((ax - x0) * ey - (ay - y0) * ex) / den
                        u = ((ax - x0) * dy - (ay - y0) * dx) / den
                        if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
                            ts.add(min(1.0, max(0.0, t)))
        return sorted(ts)

    def elevation_at(self, x: float, y: float) -> float | None:
        """Elevation at (easting, northing) by linear interpolation, or None off the surface."""
        for idx in self.grid.get((self._ix(x), self._iy(y)), ()):
            (x1, y1, z1), (x2, y2, z2), (x3, y3, z3) = self.triangles[idx]
            det = (y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3)
            if abs(det) < 1e-12:
                continue
            a = ((y2 - y3) * (x - x3) + (x3 - x2) * (y - y3)) / det
            b = ((y3 - y1) * (x - x3) + (x1 - x3) * (y - y3)) / det
            c = 1.0 - a - b
            eps = -1e-9
            if a >= eps and b >= eps and c >= eps:
                return a * z1 + b * z2 + c * z3
        return None
