"""Continuous surface geometry and junction blending shared by fitting and rasterization."""

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from shapely import STRtree, distance, line_locate_point, points, union_all
from shapely.geometry import LineString
from shapely.geometry.base import BaseGeometry

from .config import Config
from .road_geometry import Junction, POSITION_TOLERANCE, Road


class CentrelineProjection:
    def __init__(self, road: Road) -> None:
        self.line = road.line
        self.blend = road.width / 4
        vertices = np.asarray(road.line.coords)
        self.starts = vertices[:-1]
        self.segments = np.diff(vertices, axis=0)
        self.lengths = np.linalg.norm(self.segments, axis=1)
        self.stations = np.concatenate([[0], np.cumsum(self.lengths)])
        self.tree = STRtree([LineString([a, b]) for a, b in zip(vertices, vertices[1:])])

    def locate(self, xy: NDArray, geometry: NDArray) -> tuple[NDArray, NDArray]:
        offset = distance(self.line, geometry)
        if len(self.lengths) == 1:
            return line_locate_point(self.line, geometry), offset

        # Blend near-tied segment projections so the station stays continuous in bends.
        point, segment = self.tree.query(geometry, predicate="dwithin", distance=offset + self.blend)
        delta = xy[point] - self.starts[segment]
        direction = self.segments[segment]
        length = self.lengths[segment]
        t = np.clip(np.einsum("ij,ij->i", delta, direction) / length**2, 0, 1)
        separation = np.linalg.norm(delta - t[:, None] * direction, axis=1)
        share = np.clip(1 - (separation - offset[point]) / self.blend, 0, 1) ** 2
        weights = share / np.maximum(separation, POSITION_TOLERANCE) ** 2
        candidate = self.stations[segment] + t * length
        total = np.bincount(point, weights=candidate * weights, minlength=len(xy))
        weight_sum = np.bincount(point, weights=weights, minlength=len(xy))
        station = total / weight_sum
        on_line = offset <= POSITION_TOLERANCE
        station[on_line] = line_locate_point(self.line, geometry[on_line])
        return station, offset


@dataclass(frozen=True)
class JunctionPatch:
    core: BaseGeometry
    roads: tuple[int, ...]


def _junction_patches(junctions: list[Junction], transition: float) -> list[JunctionPatch]:
    if not junctions:
        return []
    cores = [junction.core for junction in junctions]
    tree = STRtree(cores)
    patches = []
    seen = set()
    for index in range(len(cores)):
        if index in seen:
            continue
        group = [index]
        seen.add(index)
        for member in group:
            for neighbour in tree.query(cores[member], predicate="dwithin", distance=2 * transition):
                if neighbour not in seen:
                    seen.add(neighbour)
                    group.append(neighbour)
        roads = tuple(sorted({road for member in group for road in junctions[member].roads}))
        patches.append(JunctionPatch(union_all([cores[member] for member in group]), roads))
    return patches


@dataclass(frozen=True)
class Contribution:
    points: NDArray[np.intp]
    road: int
    station: NDArray[np.float64]
    weight: NDArray[np.float64]


class Surface:
    """Surface elevation is a weighted sum of profile heights plus a fixed crown offset."""

    def __init__(self, roads: list[Road], junctions: list[Junction], config: Config) -> None:
        self.projections = [CentrelineProjection(road) for road in roads]
        self.transition = config.junction_transition
        self.cross_slope = config.cross_slope
        self.patches: list[list[JunctionPatch]] = [[] for _ in roads]
        for patch in _junction_patches(junctions, self.transition):
            for road in patch.roads:
                self.patches[road].append(patch)

    def terms(self, road: int, x: NDArray, y: NDArray) -> tuple[list[Contribution], NDArray]:
        xy = np.column_stack((x, y))
        geometry = points(xy)
        station, offset = self.projections[road].locate(xy, geometry)
        full_weight = np.ones(len(xy))
        crown = np.zeros(len(xy))
        terms = []
        for patch in self.patches[road]:
            selected = np.flatnonzero(distance(patch.core, geometry) < self.transition)
            if not len(selected):
                continue
            t = 1 - distance(patch.core, geometry[selected]) / self.transition
            transition = t * t * (3 - 2 * t)
            full_weight[selected] -= transition
            stations, offsets = zip(*[
                (station[selected], offset[selected]) if member == road
                else self.projections[member].locate(xy[selected], geometry[selected])
                for member in patch.roads
            ])
            distances = np.asarray(offsets)
            inverse_square = 1 / np.maximum(distances, POSITION_TOLERANCE) ** 2
            on_axis = distances <= POSITION_TOLERANCE
            at_centreline = on_axis.any(axis=0)
            inverse_square[:, at_centreline] = on_axis[:, at_centreline]
            weights = transition * inverse_square / inverse_square.sum(axis=0)
            for member, along, weight in zip(patch.roads, stations, weights):
                terms.append(Contribution(selected, member, along, weight))
            crown[selected] -= self.cross_slope * np.sum(weights * distances, axis=0)
        crown -= self.cross_slope * full_weight * offset
        terms.append(Contribution(np.arange(len(xy)), road, station, full_weight))
        return terms, crown
