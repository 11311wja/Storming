"""Estimate fixed housing elevations and find straight driveway connections."""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points

from .road_geometry import Road, RoadLayoutError
from .spatial import LocalPlan
from .terrain import Terrain
from .vector_inputs import read_features


@dataclass(frozen=True)
class House:
    id: str
    footprint: BaseGeometry
    elevation: float
    elevation_source: str


@dataclass(frozen=True)
class Driveway:
    house: House
    road_index: int
    road_point: Point
    house_point: Point
    distance: float


def load_houses(
    path: Path, terrain: Terrain, unlabelled_crs: str | None = None, *,
    plan: LocalPlan | None = None, omitted: list[str] | None = None,
) -> list[House]:
    houses = []
    for house_id, geom, _ in read_features(path, terrain.grid.crs, unlabelled_crs, plan=plan):
        if geom.geom_type not in {"Polygon", "MultiPolygon"}:
            raise ValueError(f"House {house_id!r}: expected a polygon")
        rows, cols = terrain.grid.cells_in(geom)
        valid = terrain.valid[rows, cols]
        source = "footprint_median"
        if valid.any():
            elevation = float(np.median(terrain.elevation[rows[valid], cols[valid]]))
        elif len(rows):
            elevation = np.nan
        else:
            point = geom.representative_point()
            elevation = float(terrain.sample(point.x, point.y))
            source = "interpolated_subpixel_footprint"
        if not np.isfinite(elevation):
            if omitted is not None:
                omitted.append(house_id)
                continue
            if len(rows):
                raise ValueError(f"House {house_id!r}: all terrain cells within its footprint are NoData")
            raise ValueError(f"House {house_id!r}: footprint has no valid terrain; check the map extent and alignment")
        houses.append(House(house_id, geom, elevation, source))
    return houses


def connect_houses(houses: list[House], roads: list[Road], max_distance: float) -> list[Driveway]:
    corridors = [road.footprint for road in roads]
    road_tree = STRtree(corridors)
    house_tree = STRtree([house.footprint for house in houses])
    connections = []
    for index, house in enumerate(houses):
        for i in road_tree.query(house.footprint, predicate="intersects"):
            if house.footprint.intersection(corridors[i]).area > 0:
                raise RoadLayoutError(f"Road {roads[i].id!r} overlaps housing footprint {house.id!r}")
        candidates = road_tree.query(house.footprint, predicate="dwithin", distance=max_distance)
        nearby = sorted(candidates, key=lambda i: (house.footprint.distance(corridors[i]), roads[i].id))
        for i in nearby:
            home, road = nearest_points(house.footprint, corridors[i])
            distance = home.distance(road)
            if distance > 0:
                path = LineString([home, road])
                blockers = house_tree.query(path, predicate="intersects")
                if any(other != index and path.relate_pattern(houses[other].footprint, "T********")
                       for other in blockers):
                    continue
            connections.append(Driveway(house, int(i), road, home, distance))
            break
    return connections
