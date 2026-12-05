"""Orchestrate Phase 1 and package the engineering validation results."""

from dataclasses import asdict, dataclass

import numpy as np
from shapely import STRtree

from .areas import Area
from .config import Config
from .housing import House, connect_houses
from .rasterization import AREA_TYPES, CellType, RasterizedTerrain, edge_report, rasterize
from .road_geometry import Road, RoadLayoutError, find_junctions
from .road_optimization import OptimizationError, Profile, fit_profiles, surface_elevation
from .road_surface import Surface
from .terrain import Terrain


@dataclass(frozen=True)
class Generation:
    raster: RasterizedTerrain
    profiles: list[Profile]
    report: dict


def generate(
    terrain: Terrain, roads: list[Road], houses: list[House], config: Config,
    *, areas: dict[CellType, list[Area]] | None = None, allow_existing_surface: bool = False,
) -> Generation:
    zones = [(cell, area) for cell in AREA_TYPES for area in (areas or {}).get(cell, ())]
    if not roads and not zones:
        raise ValueError("Add a road, water area, or blocking area before running.")
    polygons = [area.footprint for _, area in zones]
    tree = STRtree(polygons)
    fit_problem = None
    try:
        for road in roads:
            for index in tree.query(road.footprint, predicate="intersects"):
                if road.footprint.intersection(polygons[index]).area > 0:
                    cell, area = zones[index]
                    raise RoadLayoutError(f"Road {road.id!r} overlaps {cell.name.lower()} area {area.id!r}. Move the road or area and run again.")
        driveways = connect_houses(houses, roads, config.max_driveway_distance) if roads else []
        junctions = find_junctions(roads) if roads else []
        surface = Surface(roads, junctions, config)
        profiles = fit_profiles(terrain, roads, junctions, driveways, surface, config) if roads else []
    except (RoadLayoutError, OptimizationError) as error:
        if not allow_existing_surface:
            raise
        fit_problem = str(error)
        driveways, junctions, profiles = [], [], []
        surface = Surface([], [], config)
    raster = rasterize(terrain, roads, houses, surface, profiles, areas=areas)
    edges = edge_report(terrain, roads if profiles else [], surface, profiles, config.edge_jump_threshold)

    connections = {driveway.house.id: driveway for driveway in driveways}
    house_report = []
    for house in houses:
        info = {"id": house.id, "elevation": house.elevation, "elevation_source": house.elevation_source}
        driveway = connections.get(house.id)
        if driveway is None:
            info["driveway"] = None
        else:
            x, y = driveway.road_point.coords[0]
            z = float(surface_elevation(surface, profiles, driveway.road_index, np.array([x]), np.array([y]))[0])
            rise = house.elevation - z
            info["driveway"] = {
                "road": roads[driveway.road_index].id,
                "road_point": [x, y],
                "house_point": list(driveway.house_point.coords[0]),
                "distance": driveway.distance,
                "road_elevation": z,
                "rise_to_house": rise,
                "grade_to_house": rise / driveway.distance if driveway.distance else None,
            }
        house_report.append(info)

    junction_report = []
    for junction in junctions:
        approaches = []
        for i, station in zip(junction.roads, junction.stations):
            approaches.append({
                "road": roads[i].id,
                "station": station,
                "point": list(roads[i].line.interpolate(station).coords[0]),
                "elevation": float(profiles[i].evaluate(station)),
            })
        mismatch = abs(approaches[0]["elevation"] - approaches[1]["elevation"])
        junction_report.append({"approaches": approaches, "elevation_mismatch": mismatch})

    road_report = [
        {
            "id": road.id,
            "profile_mode": road.profile_mode,
            "station": profile.station.tolist(),
            "terrain_elevation": profile.original.tolist(),
            "road_elevation": profile.elevation.tolist(),
            "station_grade": profile.grade.tolist(),
            "interval_curvature": profile.curvature.tolist(),
            "max_abs_grade": float(np.max(np.abs(profile.grade))),
            "max_abs_curvature": float(np.max(np.abs(profile.curvature))),
        }
        for road, profile in zip(roads, profiles)
    ]
    sampled = set(raster.sampled_roads)
    report = {
        "config": asdict(config),
        "road_cells": int(np.count_nonzero(raster.classification == CellType.ROAD)),
        "water_cells": int(np.count_nonzero(raster.classification == CellType.WATER)),
        "blocking_cells": int(np.count_nonzero(raster.classification == CellType.BLOCKING)),
        "roads_without_gridded_surface": [road.id for road in roads if road.id not in sampled],
        "roads": road_report,
        "junctions": junction_report,
        "houses": house_report,
        "road_edges": edges,
    }
    if fit_problem:
        report["road_fit_problem"] = fit_problem
    return Generation(raster, profiles, report)
