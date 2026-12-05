"""Rasterize the continuous road surface and inspect exposed road edges."""

from dataclasses import dataclass
from enum import IntEnum
from math import hypot

import numpy as np
from numpy.typing import NDArray
from shapely import STRtree, get_parts, points, union_all

from .areas import Area
from .housing import House
from .road_geometry import POSITION_TOLERANCE, Road
from .road_optimization import Profile, surface_elevation
from .road_surface import Surface
from .terrain import Terrain


class CellType(IntEnum):
    UNCLASSIFIED = 0
    ROAD = 1
    WATER = 2
    BLOCKING = 3


CELL_TYPES = {int(cell): cell.name.lower() for cell in CellType}
CELL_TYPES[CellType.UNCLASSIFIED] = None
AREA_TYPES = (CellType.WATER, CellType.BLOCKING)


@dataclass(frozen=True)
class RasterizedTerrain:
    elevation: NDArray[np.float64]
    classification: NDArray[np.uint8]
    sampled_roads: list[str]


def rasterize(
    terrain: Terrain, roads: list[Road], houses: list[House], surface: Surface, profiles: list[Profile],
    *, areas: dict[CellType, list[Area]] | None = None,
) -> RasterizedTerrain:
    elevation = terrain.elevation.copy()
    classification = np.full(terrain.grid.shape, CellType.UNCLASSIFIED, dtype=np.uint8)
    for cell in AREA_TYPES:
        for area in (areas or {}).get(cell, ()):
            rows, cols = terrain.grid.cells_in(area.footprint)
            valid = terrain.valid[rows, cols]
            classification[rows[valid], cols[valid]] = cell
    eligible = terrain.valid.copy()
    for house in houses:
        rows, cols = terrain.grid.cells_in(house.footprint)
        eligible[rows, cols] = False
    sampled = []
    for i, road in enumerate(roads):
        rows, cols = terrain.grid.cells_in(road.footprint)
        keep = eligible[rows, cols]
        rows, cols = rows[keep], cols[keep]
        if not len(rows):
            continue
        sampled.append(road.id)
        new = classification[rows, cols] == CellType.UNCLASSIFIED
        rows, cols = rows[new], cols[new]
        if len(rows):
            if profiles:
                x, y = terrain.grid.xy(rows, cols)
                elevation[rows, cols] = surface_elevation(surface, profiles, i, x, y)
            classification[rows, cols] = CellType.ROAD
    return RasterizedTerrain(elevation, classification, sampled)


def edge_report(
    terrain: Terrain, roads: list[Road], surface: Surface, profiles: list[Profile], threshold: float
) -> dict:
    footprints = [road.footprint for road in roads]
    boundary = union_all(footprints).boundary
    affine = terrain.grid.transform
    spacing = min(hypot(affine.a, affine.d), hypot(affine.b, affine.e))
    if not roads:
        return {
            "threshold": threshold, "maximum_sample_spacing": spacing,
            "sample_count": 0, "skipped_samples": 0, "max_abs_jump": None, "significant_jumps": [],
        }
    samples = []
    for ring in get_parts(boundary):
        coordinates = np.asarray(ring.coords)
        starts = coordinates[:-1]
        segments = np.diff(coordinates, axis=0)
        counts = np.maximum(1, np.ceil(np.linalg.norm(segments, axis=1) / spacing).astype(np.intp))
        segments_at_samples = np.repeat(np.arange(len(segments)), counts)
        steps = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)
        fractions = steps / counts[segments_at_samples]
        xy = starts[segments_at_samples] + fractions[:, None] * segments[segments_at_samples]
        samples.append(xy)
    xy = np.concatenate(samples)
    idx, candidates = STRtree(footprints).query(points(xy), predicate="dwithin", distance=POSITION_TOLERANCE)
    owner = np.full(len(xy), len(roads), dtype=np.intp)
    np.minimum.at(owner, idx, candidates)
    original = terrain.sample(xy[:, 0], xy[:, 1])
    usable = np.isfinite(original) & (owner < len(roads))
    jumps = []
    max_abs_jump = None
    for i, road in enumerate(roads):
        indices = np.flatnonzero(usable & (owner == i))
        if not len(indices):
            continue
        x, y = xy[indices].T
        modified = surface_elevation(surface, profiles, i, x, y)
        differences = modified - original[indices]
        max_abs_jump = max(max_abs_jump or 0.0, float(np.max(np.abs(differences))))
        for local in np.flatnonzero(np.abs(differences) > threshold):
            jumps.append({
                "road": road.id, "x": float(x[local]), "y": float(y[local]),
                "road_elevation": float(modified[local]),
                "terrain_elevation": float(original[indices[local]]),
                "road_minus_terrain": float(differences[local]),
            })
    jumps.sort(key=lambda jump: -abs(jump["road_minus_terrain"]))
    return {
        "threshold": threshold,
        "maximum_sample_spacing": spacing,
        "sample_count": int(usable.sum()),
        "skipped_samples": int((~usable).sum()),
        "max_abs_jump": max_abs_jump,
        "significant_jumps": jumps,
    }
