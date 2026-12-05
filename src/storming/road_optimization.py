"""Fit continuous piecewise quadratic vertical profiles with a sparse convex QP."""

from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray
import osqp
from scipy import sparse

from .config import Config
from .housing import Driveway
from .road_geometry import Junction, Road, RoadLayoutError, station_geometry
from .road_surface import Surface
from .terrain import Terrain


# Absolute tolerance on the assembled physical-unit constraints after solving.
CONSTRAINT_TOLERANCE = 1e-6


class OptimizationError(RuntimeError):
    """A feasible profile could not be produced."""


@dataclass(frozen=True)
class Profile:
    station: NDArray[np.float64]
    original: NDArray[np.float64]
    elevation: NDArray[np.float64]
    grade: NDArray[np.float64]

    @property
    def curvature(self) -> NDArray[np.float64]:
        return np.diff(self.grade) / np.diff(self.station)

    def evaluate(self, station: ArrayLike) -> NDArray[np.float64]:
        i, a, b = _basis(self.station, station)
        return self.elevation[i] + a * self.grade[i] + b * self.grade[i + 1]


def _basis(stations: NDArray, at: ArrayLike) -> tuple[NDArray, NDArray, NDArray]:
    s = np.clip(at, stations[0], stations[-1])
    i = np.clip(np.searchsorted(stations, s, side="right") - 1, 0, len(stations) - 2)
    offset = s - stations[i]
    b = offset**2 / (2 * (stations[i + 1] - stations[i]))
    return i, offset - b, b


class _Constraints:
    def __init__(self, size: int) -> None:
        self.size = size
        self.rows: list[int] = []
        self.columns: list[int] = []
        self.data: list[float] = []
        self.lower: list[float] = []
        self.upper: list[float] = []

    def add(self, terms: list[tuple[int, float]], lower: float, upper: float) -> None:
        for column, value in terms:
            if value:
                self.rows.append(len(self.lower))
                self.columns.append(column)
                self.data.append(value)
        self.lower.append(lower)
        self.upper.append(upper)

    def matrix(self) -> sparse.csc_matrix:
        return sparse.csc_matrix(
            (self.data, (self.rows, self.columns)), shape=(len(self.lower), self.size)
        )


def fit_profiles(
    terrain: Terrain,
    roads: list[Road],
    junctions: list[Junction],
    driveways: list[Driveway],
    surface: Surface,
    config: Config,
) -> list[Profile]:
    anchors: list[list[float]] = [[] for _ in roads]
    for junction in junctions:
        for road_index, station in zip(junction.roads, junction.stations):
            anchors[road_index].append(station)
    total_length = sum(road.line.length for road in roads)
    if total_length / config.station_spacing + 2 * (len(roads) + len(junctions)) > 100_000:
        raise RoadLayoutError("The model would exceed 100,000 profile stations; increase station spacing or check the map scale")
    stations, samples = [], []
    for road, anchors_on_road in zip(roads, anchors):
        station = station_geometry(road, config.station_spacing, anchors_on_road)
        xy = np.array([point.coords[0] for point in road.line.interpolate(station)])
        sample = terrain.sample(xy[:, 0], xy[:, 1])
        if not np.isfinite(sample).all():
            first = np.flatnonzero(~np.isfinite(sample))[0]
            where = "its starting point" if first == 0 else f"{station[first]:.1f} m from its start"
            raise RoadLayoutError(
                f"Road {road.id!r} has no terrain elevation at {where}. "
                "Move the road onto covered terrain or use an elevation map that covers the whole road."
            )
        stations.append(station)
        samples.append(sample)

    offsets = np.concatenate([[0], np.cumsum([len(s) for s in stations])])
    count = int(offsets[-1])
    datum = float(np.median(np.concatenate(samples)))
    constraints = _Constraints(2 * count)
    linear = np.zeros(2 * count)
    fidelity = np.empty(count)
    curvature_weights = []
    for road_index, (station, sample) in enumerate(zip(stations, samples)):
        start, end = offsets[road_index:road_index + 2]
        step = np.diff(station)
        weight = np.concatenate([step, [0]]) / 2 + np.concatenate([[0], step]) / 2
        fidelity[start:end] = weight
        linear[start:end] = -2 * weight * (sample - datum)
        grade_limit = config.max_road_grade
        for j in range(start, end):
            constraints.add([(count + j, 1)], -grade_limit, grade_limit)
        mode = roads[road_index].profile_mode
        curvature_limit = 0.0 if mode == "straight" else config.max_vertical_curvature
        for j, length in zip(range(start, end - 1), step):
            g = count + j
            constraints.add([(j + 1, 1), (j, -1), (g, -length / 2), (g + 1, -length / 2)], 0, 0)
            constraints.add([(g + 1, 1 / length), (g, -1 / length)], -curvature_limit, curvature_limit)
        # Integrated squared curvature yields a tridiagonal block on the grades.
        weight_scale = 10 if mode == "smoother" else 1
        curvature_weights.append(config.smoothness * weight_scale / step)

    grade_blocks = []
    for weight in curvature_weights:
        diagonal = np.concatenate([weight, [0]]) + np.concatenate([[0], weight])
        grade_blocks.append(sparse.diags([diagonal, -weight], [0, 1], format="csc"))
    quadratic = 2 * sparse.block_diag([sparse.diags(fidelity), *grade_blocks], format="csc")

    def elevation_terms(road: int, station: float, weight: float) -> list[tuple[int, float]]:
        index, a, b = _basis(stations[road], station)
        j = int(offsets[road] + index)
        return [(j, weight), (count + j, weight * a), (count + j + 1, weight * b)]

    for junction in junctions:
        a, b = junction.roads
        s, t = junction.stations
        constraints.add(elevation_terms(a, s, 1) + elevation_terms(b, t, -1), 0, 0)
    for driveway in driveways:
        x, y = driveway.road_point.coords[0]
        parts, crown = surface.terms(driveway.road_index, np.array([x]), np.array([y]))
        terms = []
        for part in parts:
            terms.extend(elevation_terms(part.road, part.station[0], part.weight[0]))
        target = driveway.house.elevation - datum - crown[0]
        tolerance = config.max_driveway_grade * driveway.distance
        constraints.add(terms, target - tolerance, target + tolerance)

    matrix = constraints.matrix()
    lower, upper = np.array(constraints.lower), np.array(constraints.upper)
    solver = osqp.OSQP()
    solver.setup(
        P=quadratic, q=linear, A=matrix, l=lower, u=upper, verbose=False, polishing=True,
        eps_abs=1e-9, eps_rel=1e-9, max_iter=100_000,
    )
    result = solver.solve(raise_error=False)
    status = result.info.status.lower()
    if status.startswith("primal infeasible"):
        raise OptimizationError(
            f"Infeasible road profiles ({status}); check grade, curvature, junction, and driveway bounds "
            f"for {len(roads)} road(s), {len(junctions)} junction connection(s), and {len(driveways)} driveway(s)."
        )
    if status not in {"solved", "solved inaccurate"} or result.x is None:
        raise OptimizationError(f"Road optimization failed: {status}")
    values = matrix @ result.x
    violation = np.maximum(lower - values, values - upper).max()
    if not np.isfinite(result.x).all() or violation > CONSTRAINT_TOLERANCE:
        raise OptimizationError(f"Road optimization exceeded the constraint tolerance ({violation:.3g})")

    profiles = []
    for i, (station, sample) in enumerate(zip(stations, samples)):
        start, end = offsets[i:i + 2]
        profiles.append(Profile(station, sample, result.x[start:end] + datum, result.x[count + start:count + end]))
    return profiles


def surface_elevation(
    surface: Surface, profiles: list[Profile], road_index: int, x: NDArray, y: NDArray
) -> NDArray[np.float64]:
    parts, elevation = surface.terms(road_index, x, y)
    for part in parts:
        elevation[part.points] += part.weight * profiles[part.road].evaluate(part.station)
    return elevation
