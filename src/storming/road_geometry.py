"""Turn road features into fixed corridors, centrelines and junctions."""

from dataclasses import dataclass
from math import ceil, isfinite
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from rasterio.crs import CRS
from shapely import STRtree, get_parts, line_merge, remove_repeated_points, shortest_line, union_all
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import substring

from .vector_inputs import geometry_from_json, read_features
from .spatial import LocalPlan


POSITION_TOLERANCE = 1e-7  # metres
PROFILE_MODES = {"default", "smoother", "straight"}


class RoadLayoutError(ValueError):
    """Roads cannot be graded together with the current inputs."""


class RoadAxisError(ValueError):
    """A footprint has no unambiguous centreline."""


@dataclass(frozen=True)
class Road:
    id: str
    line: LineString
    footprint: BaseGeometry
    width: float
    profile_mode: str = "default"


@dataclass(frozen=True)
class Junction:
    roads: tuple[int, int]
    stations: tuple[float, float]
    core: BaseGeometry


def _polygon_axis(polygon: BaseGeometry, spacing: float, road_id: str) -> LineString:
    """Infer a single corridor axis from midpoints of transverse sections."""
    rectangle = np.asarray(polygon.minimum_rotated_rectangle.exterior.coords)
    edges = np.diff(rectangle, axis=0)
    length = np.linalg.norm(edges, axis=1)
    direction = edges[length.argmax()] / length.max()
    across = np.array([-direction[1], direction[0]])
    origin = np.asarray(polygon.centroid.coords[0])
    projected = (rectangle - origin) @ direction
    low, high = projected.min(), projected.max()
    inset = min(1e-5, (high - low) * 1e-4)
    cuts = np.linspace(low + inset, high - inset, max(3, ceil((high - low) / spacing) + 1))
    half_span = length.max() * 2
    midpoints = []
    message = f"Road {road_id!r}: ambiguous polygon axis; supply a centreline or split the footprint"
    for cut in cuts:
        centre = origin + cut * direction
        section = LineString([centre - half_span * across, centre + half_span * across])
        segment = polygon.intersection(section)
        if segment.geom_type != "LineString" or segment.is_empty:
            raise RoadAxisError(message)
        midpoints.append(segment.interpolate(0.5, normalized=True))
    axis = LineString(midpoints).simplify(POSITION_TOLERANCE)
    if not polygon.covers(axis):
        raise RoadAxisError(message)
    return axis


def load_roads(
    path: Path, crs: CRS, spacing: float, unlabelled_crs: str | None = None,
    *, plan: LocalPlan | None = None, profiles: dict[str, str] | None = None, allow_empty: bool = False,
    extent: BaseGeometry | None = None, omitted: list[str] | None = None,
) -> list[Road]:
    roads = []
    ids = set()
    overrides = profiles or {}
    unused = set(overrides)
    for road_id, geom, props in read_features(path, crs, unlabelled_crs, plan=plan):
        unused.discard(road_id)
        width = props.get("width")
        reach = width / 2 if type(width) in (float, int) and isfinite(width) and width > 0 else 0
        if extent is not None and geom.distance(extent) > (reach if "LineString" in geom.geom_type else 0):
            continue
        if omitted is not None and props.get("highway") in ("platform", "elevator"):
            omitted.append(f"{road_id}: {props['highway']}")
            continue
        mode = overrides.get(road_id, props.get("profile", "default"))
        if not isinstance(mode, str) or mode not in PROFILE_MODES:
            raise ValueError(f"Road {road_id!r}: profile must be default, smoother, or straight")
        if geom.geom_type not in {"LineString", "MultiLineString", "Polygon", "MultiPolygon"}:
            raise ValueError(f"Road {road_id!r}: expected a line or polygon")
        if geom.geom_type == "MultiLineString":
            geom = line_merge(geom)
        parts = get_parts(geom)
        for index, part in enumerate(parts, start=1):
            part_id = road_id if len(parts) == 1 else f"{road_id}/{index}"
            if part_id in ids:
                raise ValueError(f"Duplicate road ID {part_id!r} after splitting multipart roads")
            ids.add(part_id)
            if part.geom_type == "LineString":
                width = props.get("width")
                if isinstance(width, bool) or not isinstance(width, (int, float)) or not isfinite(width) or width <= 0:
                    raise ValueError(f"Road {part_id!r}: a centreline requires a positive width in metres")
                line = remove_repeated_points(part)
                footprint = line.buffer(width / 2, cap_style="flat", join_style="round")
            else:
                footprint = part
                if "centerline" in props:
                    if len(parts) != 1:
                        raise ValueError(f"Road {road_id!r}: split polygons to supply a centreline per part")
                    line = geometry_from_json(props["centerline"], f"Road {part_id!r} centreline")
                else:
                    try:
                        line = _polygon_axis(footprint, spacing, part_id)
                    except RoadAxisError as error:
                        if omitted is None:
                            raise
                        omitted.append(str(error))
                        continue
                if line.geom_type != "LineString" or not footprint.covers(line):
                    raise ValueError(f"Road {part_id!r}: centreline must be a line inside its footprint")
                line = remove_repeated_points(line)
                width = footprint.area / line.length
            if omitted is not None and line.is_ring and part.geom_type == "LineString":
                halves = [substring(line, 0, line.length / 2), substring(line, line.length / 2, line.length)]
                for half_index, half in enumerate(halves, 1):
                    half_id = f"{part_id}/loop-{half_index}"
                    if half_id in ids:
                        raise ValueError(f"Duplicate road ID {half_id!r} after splitting a loop")
                    ids.add(half_id)
                    roads.append(Road(half_id, half, half.buffer(width / 2, cap_style="flat", join_style="round"), float(width), mode))
                continue
            if line.length <= POSITION_TOLERANCE or not line.is_simple or line.is_ring:
                if omitted is not None:
                    omitted.append(f"{part_id}: centreline crosses itself or has no usable length")
                    continue
                raise ValueError(f"Road {part_id!r}: use an open, simple centreline of nonzero length")
            if footprint.is_empty or footprint.area == 0:
                raise ValueError(f"Road {part_id!r}: footprint is too narrow to represent in the input CRS")
            roads.append(Road(part_id, line, footprint, float(width), mode))
    if unused:
        raise ValueError(f"Profile settings refer to unknown road IDs: {', '.join(sorted(unused))}")
    if not roads and not allow_empty:
        raise ValueError("The road map contains no roads")
    return roads


def find_junctions(roads: list[Road]) -> list[Junction]:
    junctions = []
    footprints = [road.footprint for road in roads]
    for first, second in STRtree(footprints).query(footprints, predicate="intersects").T:
        if first >= second:
            continue
        a, b = roads[first], roads[second]
        core = a.footprint.intersection(b.footprint)
        crossing = a.line.intersection(b.line)
        name = f"Roads {a.id!r} and {b.id!r}"
        if crossing.length > 0:
            raise RoadLayoutError(f"{name}: centrelines share a segment; split or deduplicate the roads")
        if crossing.is_empty:
            connector = shortest_line(a.line, b.line)
            p, q = map(Point, connector.coords)
            a_end = min(p.distance(Point(a.line.coords[0])), p.distance(Point(a.line.coords[-1])))
            b_end = min(q.distance(Point(b.line.coords[0])), q.distance(Point(b.line.coords[-1])))
            continuous = union_all([a.footprint, b.footprint]).buffer(POSITION_TOLERANCE).covers(connector)
            if min(a_end, b_end) <= POSITION_TOLERANCE and continuous:
                hits = [(p, q)]
            elif core.area > 0:
                raise RoadLayoutError(f"{name}: overlapping corridors lack an identifiable at-grade junction")
            else:
                continue
        else:
            hits = [(point, point) for point in get_parts(crossing)]
        for p, q in hits:
            junctions.append(Junction((int(first), int(second)), (a.line.project(p), b.line.project(q)), core))
    return sorted(junctions, key=lambda junction: (junction.roads, junction.stations))


def station_geometry(road: Road, spacing: float, anchors: list[float]) -> NDArray[np.float64]:
    """Keep junction stations and distribute regular stations between them."""
    stops = [0.0]
    for point in sorted(anchors):
        if point - stops[-1] > POSITION_TOLERANCE and road.line.length - point > POSITION_TOLERANCE:
            stops.append(point)
    stops.append(road.line.length)
    intervals = [
        np.linspace(start, end, ceil((end - start) / spacing) + 1)[:-1]
        for start, end in zip(stops, stops[1:])
    ]
    return np.concatenate([*intervals, [road.line.length]])
