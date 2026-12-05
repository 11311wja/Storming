"""Load Phase 1 inputs and write the deliverables used by the CLI and editor."""

from dataclasses import asdict
import json
from math import hypot
from pathlib import Path

from shapely.geometry import Polygon

from .areas import load_areas
from .config import Config
from .export import save_map
from .housing import load_houses
from .pipeline import Generation, generate
from .rasterization import CellType
from .road_geometry import load_roads
from .spatial import LocalPlan
from .terrain import Terrain


def run_files(
    dem: Path, roads_path: Path, houses_path: Path, out: Path, config: Config,
    *, vector_crs: str | None = None, view_3d: bool = True, map_label: str | None = None,
    editor_url: str | None = None,
    road_plan: LocalPlan | None = None, house_plan: LocalPlan | None = None,
    road_profiles: dict[str, str] | None = None, max_cells: int | None = None,
    asset_dir: Path | None = None, allow_houses_without_terrain: bool = False,
    allow_roads_outside_terrain: bool = False,
    area_paths: dict[CellType, Path] | None = None, area_plans: dict[CellType, LocalPlan | None] | None = None,
) -> Generation:
    terrain = Terrain.load(dem, max_cells=max_cells)
    areas = {
        cell: load_areas(path, terrain.grid.crs, vector_crs, label=cell.name.title(), plan=(area_plans or {}).get(cell))
        for cell, path in (area_paths or {}).items()
    }
    roads = load_roads(
        roads_path, terrain.grid.crs, config.station_spacing, vector_crs, plan=road_plan, profiles=road_profiles,
        allow_empty=any(areas.values()),
    )
    roads_outside = []
    if allow_roads_outside_terrain and roads:
        extent = Polygon(terrain.grid.corners)
        roads_on_site = []
        for road in roads:
            if extent.intersects(road.line):
                roads_on_site.append(road)
            else:
                roads_outside.append(road.id)
        roads = roads_on_site
        if not roads and not any(extent.intersects(area.footprint) for layer in areas.values() for area in layer):
            raise ValueError("All roads are outside this terrain. Draw a road on the map or adjust the road layer.")
    omitted = [] if allow_houses_without_terrain else None
    houses = load_houses(houses_path, terrain, vector_crs, plan=house_plan, omitted=omitted)
    result = generate(terrain, roads, houses, config, areas=areas)
    if roads_outside:
        result.report["roads_outside_terrain"] = roads_outside
    if omitted:
        result.report["housing_without_terrain"] = omitted
    affine = terrain.grid.transform
    result.report["alignment"] = {
        "working_crs": terrain.grid.crs.to_string(),
        "source_terrain_crs": (terrain.source_grid or terrain.grid).crs.to_string(),
        "terrain_resampled": terrain.source_grid is not None,
        "cell_size_m": [hypot(affine.a, affine.d), hypot(affine.b, affine.e)],
        "road_plan": asdict(road_plan) if road_plan else None,
        "house_plan": asdict(house_plan) if house_plan else None,
    }
    for cell, plan in (area_plans or {}).items():
        if plan is not None:
            result.report["alignment"][f"{cell.name.lower()}_plan"] = asdict(plan)
    out.mkdir(parents=True, exist_ok=True)
    save_map(out / "terrain.npz", terrain, result.raster)
    (out / "report.json").write_text(
        json.dumps(result.report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    if view_3d:
        from .visualization import write_view

        write_view(out / "validation.html", terrain, result.raster, roads, houses, result.profiles, asset_dir=asset_dir)
    if map_label is not None:
        from .explorer import write_explorer

        write_explorer(
            out / "explorer.html", terrain, roads, houses, dem, roads_path, houses_path,
            map_label, show_result=view_3d, editor_url=editor_url, asset_dir=asset_dir,
            areas=areas, area_paths=area_paths,
        )
    return result
