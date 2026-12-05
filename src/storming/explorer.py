"""Write an offline 2D map using the same elevation and vectors as the solver."""

import base64
from html import escape
from importlib.resources import files
import json
from pathlib import Path
from string import Template

import numpy as np
from shapely import union_all
from shapely.geometry import mapping

from .housing import House
from .road_geometry import Road
from .terrain import Terrain


def _download(path: Path, media_type: str) -> dict[str, str]:
    return {
        "name": path.name,
        "type": media_type,
        "content": base64.b64encode(path.read_bytes()).decode("ascii"),
    }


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
) -> None:
    grid = terrain.grid
    corners = [
        grid.transform * (col, row)
        for col, row in ((0, 0), (grid.width, 0), (grid.width, grid.height), (0, grid.height))
    ]
    x, y = zip(*corners)
    valid_values = terrain.elevation[terrain.valid]
    values = np.where(terrain.valid, terrain.elevation, np.nan).astype("<f8", copy=False)
    payload = {
        "rows": grid.height,
        "cols": grid.width,
        "crs": grid.crs.to_string(),
        "bounds": [min(x), min(y), max(x), max(y)],
        "transform": list(grid.transform[:6]),
        "elevationRange": [float(valid_values.min()), float(valid_values.max())],
        "elevationData": base64.b64encode(values.tobytes()).decode("ascii"),
        "corridor": mapping(union_all([road.footprint for road in roads])),
        "roads": [
            {"id": road.id, "line": mapping(road.line), "footprint": mapping(road.footprint)}
            for road in roads
        ],
        "houses": [{"id": house.id, "footprint": mapping(house.footprint)} for house in houses],
        "files": {
            "dem": _download(dem_path, "image/tiff"),
            "roads": _download(roads_path, "application/geo+json"),
            "houses": _download(houses_path, "application/geo+json"),
        },
    }
    web = files("storming").joinpath("web")
    template = Template(web.joinpath("explorer.html").read_text(encoding="utf-8"))
    result_link = (
        '<a class="result-link" href="validation.html">View 3D result <span aria-hidden="true">↗</span></a>'
        if show_result else ""
    )
    path.write_text(
        template.substitute(
            css=web.joinpath("explorer.css").read_text(encoding="utf-8"),
            javascript=web.joinpath("explorer.js").read_text(encoding="utf-8"),
            label=escape(label),
            payload=json.dumps(payload, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c"),
            result_link=result_link,
        ),
        encoding="utf-8",
    )
