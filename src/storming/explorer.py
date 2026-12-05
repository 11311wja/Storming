"""Write an offline 2D map using the same elevation and vectors as the solver."""

from html import escape
from importlib.resources import files
import json
from pathlib import Path
from string import Template

from shapely import union_all
from shapely.geometry import mapping

from .areas import Area
from .housing import House
from .rasterization import CellType
from .road_geometry import Road
from .terrain import Terrain
from .terrain_display import display_terrain
from .view_assets import file_href, web_asset


def write_explorer(
    path: Path,
    terrain: Terrain,
    roads: list[Road],
    houses: list[House],
    dem_path: Path,
    roads_path: Path,
    houses_path: Path,
    label: str,
    show_result: bool,
    editor_url: str | None = None,
    *,
    asset_dir: Path | None = None,
    areas: dict[CellType, list[Area]] | None = None,
    area_paths: dict[CellType, Path] | None = None,
) -> None:
    payload = {
        **display_terrain(terrain),
        "corridor": mapping(union_all([road.footprint for road in roads])),
        "roads": [
            {"id": road.id, "line": mapping(road.line), "footprint": mapping(road.footprint)}
            for road in roads
        ],
        "houses": [{"id": house.id, "footprint": mapping(house.footprint)} for house in houses],
        "areas": {
            cell.name.lower(): [{"id": area.id, "footprint": mapping(area.footprint)} for area in polygons]
            for cell, polygons in (areas or {}).items() if polygons
        },
    }
    data = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    path.with_name("explorer-data.js").write_text(f"window.stormingExplorerData = {data};\n", encoding="utf-8")
    asset_dir = asset_dir if asset_dir is not None else path.parent / "assets"
    css = web_asset(asset_dir, "explorer.css")
    javascript = web_asset(asset_dir, "explorer.js")
    web = files("storming").joinpath("web")
    template = Template(web.joinpath("explorer.html").read_text(encoding="utf-8"))
    result_link = (
        '<a class="result-link" href="validation.html">View 3D result <span aria-hidden="true">↗</span></a>'
        if show_result else ""
    )
    path.write_text(
        template.substitute(
            css=file_href(css, path),
            javascript=file_href(javascript, path),
            label=escape(label),
            dem_href=file_href(dem_path, path),
            dem_name=escape(dem_path.name),
            roads_href=file_href(roads_path, path),
            roads_name=escape(roads_path.name),
            houses_href=file_href(houses_path, path),
            houses_name=escape(houses_path.name),
            area_layers="".join(
                f'<label><span class="swatch {key}"></span><span>{key.title()}</span>'
                f'<input type="checkbox" data-layer="{key}" checked></label>'
                for key in payload["areas"]
            ),
            area_downloads="".join(
                f'<a href="{file_href(source, path)}" download="{escape(source.name)}">'
                f'<span class="download-icon" aria-hidden="true">↓</span>{cell.name.title()} GeoJSON</a>'
                for cell, source in (area_paths or {}).items() if cell.name.lower() in payload["areas"]
            ),
            result_link=result_link,
            editor_link=(
                f'<a class="result-link" href="{escape(editor_url)}">Edit inputs</a>'
                if editor_url else ""
            ),
        ),
        encoding="utf-8",
    )
