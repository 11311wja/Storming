"""Convert editable elevation JSON into the solver's GeoTIFF input format."""

import base64
from binascii import Error as DecodeError
from contextlib import contextmanager
import json
from math import isfinite
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Callable

from affine import Affine
import numpy as np
import rasterio
from rasterio.crs import CRS

from .spatial import elevation_factor
from .terrain import Terrain


MAX_JSON_CELLS = 1_000_000
MAX_MODEL_CELLS = 32_000_000
TerrainResolver = Callable[[object], Path]


def terrain_as_json(path: Path) -> str:
    return encode_terrain(Terrain.load(path, normalize=False, max_cells=MAX_JSON_CELLS))


def encode_terrain(terrain: Terrain) -> str:
    grid = terrain.grid
    rows = [
        json.dumps([float(z) if valid else None for z, valid in zip(elevations, mask)])
        for elevations, mask in zip(terrain.elevation, terrain.valid)
    ]
    return (
        "{\n"
        f'  "crs": {json.dumps(grid.crs.to_string())},\n'
        f'  "transform": {json.dumps(list(grid.transform[:6]))},\n'
        '  "elevation": [\n    ' + ",\n    ".join(rows) + "\n  ]\n}"
    )


def _parse_json(text: str, label: str) -> object:
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{label}: {error}") from error


def write_vector(path: Path, value: object, label: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Paste or upload the {label} GeoJSON.")
    document = _parse_json(value, f"{label.capitalize()} GeoJSON")
    if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
        raise ValueError(f"{label.capitalize()} GeoJSON must be a FeatureCollection.")
    path.write_text(value, encoding="utf-8")


def _write_json_dem(path: Path, text: str) -> None:
    document = _parse_json(text, "Terrain JSON")
    if not isinstance(document, dict):
        raise ValueError("Terrain JSON must contain crs, transform, and elevation.")
    cells = document.get("elevation")
    if not isinstance(cells, list) or not cells or not isinstance(cells[0], list) or not cells[0]:
        raise ValueError("Terrain elevation must be a nonempty 2D array.")
    width, height = len(cells[0]), len(cells)
    if width * height > MAX_JSON_CELLS:
        raise ValueError(f"Terrain JSON supports up to {MAX_JSON_CELLS:,} cells. Import a GeoTIFF for larger grids.")
    if any(not isinstance(row, list) or len(row) != width for row in cells):
        raise ValueError("Every terrain elevation row must have the same length.")
    if any(z is not None and type(z) not in {int, float} for row in cells for z in row):
        raise ValueError("Terrain elevation cells must be numbers or null.")
    try:
        elevation = np.asarray(cells, dtype=np.float64)
    except OverflowError as error:
        raise ValueError("Terrain elevation values exceed the supported range.") from error
    if np.isinf(elevation).any() or not np.isfinite(elevation).any():
        raise ValueError("Terrain elevations must be finite or null, with at least one valid cell.")
    if any(z is not None and not isfinite(z) for row in cells for z in row):
        raise ValueError("Use null for missing elevation values.")
    transform = document.get("transform")
    if (
        not isinstance(transform, list) or len(transform) != 6
        or any(type(value) not in {int, float} or not isfinite(value) for value in transform)
    ):
        raise ValueError("Terrain transform must contain six finite affine coefficients.")
    affine = Affine(*transform)
    if affine.is_degenerate or not isfinite(affine.determinant):
        raise ValueError("Terrain transform must be invertible.")
    name = document.get("crs")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Terrain JSON requires a CRS, such as EPSG:26917 or EPSG:4326.")
    crs = CRS.from_user_input(name)
    if not (crs.is_projected or crs.is_geographic):
        raise ValueError("Terrain JSON must declare a geographic or projected CRS.")
    unit = document.get("elevationUnit", "m")
    if not isinstance(unit, str):
        raise ValueError("Terrain elevationUnit must be a unit name, such as m or ft.")
    elevation_factor(unit)
    with rasterio.open(
        path, "w", driver="GTiff", dtype="float64", count=1, width=width, height=height,
        crs=crs, transform=affine, nodata=float("nan"), compress="deflate",
    ) as dataset:
        dataset.write(elevation, 1)
        dataset.set_band_unit(1, unit)


def write_dem(path: Path, terrain: object, resolve: TerrainResolver | None = None) -> None:
    if not isinstance(terrain, dict):
        raise ValueError("Paste the terrain JSON or import an elevation GeoTIFF.")
    if "file" in terrain and resolve is not None:
        copyfile(resolve(terrain["file"]), path)
        return
    if isinstance(terrain.get("json"), str) and terrain["json"].strip():
        _write_json_dem(path, terrain["json"])
        return
    if not isinstance(terrain.get("geotiff"), str):
        raise ValueError("Paste the terrain JSON or import an elevation GeoTIFF.")
    try:
        path.write_bytes(base64.b64decode(terrain["geotiff"], validate=True))
    except (DecodeError, ValueError) as error:
        raise ValueError("The uploaded GeoTIFF could not be decoded.") from error


@contextmanager
def terrain_input(terrain: object, resolve: TerrainResolver):
    if isinstance(terrain, dict) and "file" in terrain:
        yield resolve(terrain["file"])
        return
    with TemporaryDirectory() as scratch:
        path = Path(scratch) / "terrain.tif"
        write_dem(path, terrain)
        yield path
