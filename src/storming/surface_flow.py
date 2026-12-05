"""D8 runoff on the Phase 1 surface, with explicit depression spill and storage."""

from dataclasses import dataclass
from heapq import heappop, heappush

import numpy as np
from scipy import ndimage

from .terrain import Terrain


D8 = ((-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1))


@dataclass
class SurfaceFlow:
    receiver: np.ndarray
    order: np.ndarray
    direction: np.ndarray
    gradient: np.ndarray
    local: np.ndarray
    upstream: np.ndarray
    area: np.ndarray
    local_area: np.ndarray
    root: np.ndarray
    depth: np.ndarray
    basins: np.ndarray
    closed: list[int]
    cell_area: float

    def events(self, cells):
        """Collapse ordinary D8 links between hydraulic constraints and inlets."""
        index = np.full(self.receiver.size, -1, dtype=np.int32)
        index[cells] = np.arange(len(cells))
        first = index.copy()
        downstream = np.full(len(cells), -1, dtype=np.int32)
        for cell in self.order:
            target = self.receiver[cell]
            following = first[target] if target >= 0 else -1
            event = index[cell]
            if event >= 0:
                downstream[event] = following
            else:
                first[cell] = following
        keep = first >= 0
        lateral = np.bincount(first[keep], weights=self.local[keep], minlength=len(cells))
        return downstream, lateral

    def inlet_catchments(self, cells, fraction):
        """Route runoff and effective catchment area through selected inlets."""
        capture = dict(zip(cells, fraction))
        area = self.local_area.copy()
        flow = self.local.copy()
        catchments = np.full(self.area.size, -1, dtype=np.int32)
        for cell in self.order:
            receiver = self.receiver[cell]
            catchments[cell] = cell if cell in capture else (
                catchments[receiver] if receiver >= 0 else -1
            )
        collected = {}
        for cell in self.order[::-1]:
            share = capture.get(cell, 0)
            if share:
                collected[cell] = (area[cell] * share, flow[cell] * share)
                area[cell] *= 1 - share
                flow[cell] *= 1 - share
            receiver = self.receiver[cell]
            if receiver >= 0:
                area[receiver] += area[cell]
                flow[receiver] += flow[cell]
        return collected, catchments, flow


def analyze_flow(terrain: Terrain, roofs, blocked, coefficients, rainfall, *, boundary=None) -> SurfaceFlow:
    height, width = terrain.grid.shape
    z = terrain.elevation.ravel()
    active = (terrain.valid & ~roofs & ~blocked).ravel()
    if not active.any():
        raise ValueError("This area has no terrain available for surface runoff.")
    total = width * height
    receiver = np.full(total, -1, dtype=np.int32)
    direction = np.zeros(total, dtype=np.uint8)
    filled = np.full(total, np.inf)
    rank = np.full(total, -1, dtype=np.int32)
    order = []
    closed = []
    heap = []
    border = boundary
    if border is None:
        border = np.zeros((height, width), dtype=bool)
        border[[0, -1], :] = border[:, [0, -1]] = True
    for cell in np.flatnonzero(border.ravel() & active):
        filled[cell] = z[cell]
        heappush(heap, (z[cell], int(cell)))

    # Find fully enclosed components once. Their lowest cell stores flow and
    # has no downstream path. NoData, buildings and blocking cells are walls.
    labels, _ = ndimage.label(active.reshape(height, width), np.ones((3, 3)))
    exterior = np.unique(labels[border])
    enclosed = np.flatnonzero(active & ~np.isin(labels.ravel(), exterior))
    if enclosed.size:
        for label in np.unique(labels.ravel()[enclosed]):
            component = enclosed[labels.ravel()[enclosed] == label]
            cell = int(component[np.argmin(z[component])])
            filled[cell] = z[cell]
            closed.append(cell)
            heappush(heap, (z[cell], cell))

    transform = terrain.grid.transform
    offsets = [(dr, dc, dr * width + dc) for dr, dc in D8]
    while heap:
        level, cell = heappop(heap)
        rank[cell] = len(order)
        order.append(cell)
        row, col = divmod(cell, width)
        for dr, dc, offset in offsets:
            if not (0 <= row + dr < height and 0 <= col + dc < width):
                continue
            other = cell + offset
            if not active[other] or filled[other] != np.inf:
                continue
            filled[other] = max(z[other], level)
            heappush(heap, (filled[other], int(other)))
            receiver[other] = cell

    # Steepest downstream slope on the filled surface. On flats keep the
    # flood-tree path, which links equal-height cells in a cycle-free order.
    best_slope = np.zeros(total)
    gradient = np.zeros(total)
    indices = np.asarray(order, dtype=np.int32)
    rows, cols = np.divmod(indices, width)
    for code, (dr, dc, delta) in enumerate(offsets, 1):
        source = indices[(rows + dr >= 0) & (rows + dr < height) & (cols + dc >= 0) & (cols + dc < width)]
        target = source + delta
        keep = active[target]
        source, target = source[keep], target[keep]
        length = np.hypot(transform.a * dc + transform.b * dr, transform.d * dc + transform.e * dr)
        gradient[source] = np.maximum(gradient[source], (z[source] - z[target]) / length)
        direction[source[receiver[source] == target]] = code
        slope = (filled[source] - filled[target]) / length
        keep = (rank[target] < rank[source]) & (slope > best_slope[source])
        best_slope[source[keep]] = slope[keep]
        receiver[source[keep]] = target[keep]
        direction[source[keep]] = code

    cell_area = abs(transform.determinant)
    local = np.zeros(total)
    local[active] = coefficients.ravel()[active] * cell_area * rainfall / 3_600_000
    # Assign each valid roof pixel's runoff to the nearest active pixel.
    roof_cells = roofs & terrain.valid
    area = active.astype(float) * cell_area
    if roof_cells.any():
        nearest = ndimage.distance_transform_edt(
            ~active.reshape(height, width), sampling=terrain.grid.cell_size[::-1],
            return_distances=False, return_indices=True,
        )
        recipients = nearest[0][roof_cells] * width + nearest[1][roof_cells]
        np.add.at(local, recipients, cell_area * rainfall / 3_600_000)
        np.add.at(area, recipients, cell_area)
    upstream = local.copy()
    local_area = area.copy()
    for cell in indices[::-1]:
        target = receiver[cell]
        if target >= 0:
            upstream[target] += upstream[cell]
            area[target] += area[cell]
    root = np.full(total, -1, dtype=np.int32)
    for cell in indices:
        target = receiver[cell]
        root[cell] = cell if target < 0 else root[target]
    depth = np.zeros(total)
    depth[active] = filled[active] - z[active]
    basins, _ = ndimage.label(depth.reshape(height, width) > 1e-6, np.ones((3, 3)))
    return SurfaceFlow(receiver, indices, direction, gradient, local, upstream, area, local_area, root,
                       depth, basins.ravel(), closed, cell_area)
