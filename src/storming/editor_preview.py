"""Prepare editor previews in the same working coordinates as the model."""

from contextlib import ExitStack
from math import ceil, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.errors import RasterioIOError
from rasterio.transform import from_origin
from shapely.geometry import mapping

from .editor_inputs import MAX_MODEL_CELLS, write_vector
from .spatial import LocalPlan, metric_crs
from .terrain import Grid, elevation_reader, read_elevations, terrain_grids
from .terrain_display import PREVIEW_SIDE, display_payload
from .vector_inputs import read_features


def _number(value: object, label: str) -> float:
    if type(value) not in {int, float} or not isfinite(value):
        raise ValueError(f"{label} must be a number.")
    return float(value)


def preview_terrain(path: Path) -> dict:
    try:
        with rasterio.Env(GDAL_CACHEMAX=64 * 1024 * 1024), rasterio.open(path, driver="GTiff") as source:
            native, working = terrain_grids(source)
            preview = working.for_display(PREVIEW_SIDE)
            if working is native:
                elevation, valid = read_elevations(source, source, out_shape=preview.shape)
            else:
                with elevation_reader(source, preview) as reader:
                    elevation, valid = read_elevations(reader, source)
    except RasterioIOError as error:
        raise ValueError("Could not read the elevation GeoTIFF. Choose a valid .tif or .tiff file.") from error
    return {**display_payload(working, preview, elevation, valid), "maxModelCells": MAX_MODEL_CELLS}


def _custom_grid(dimensions: dict, existing: Grid | None) -> Grid:
    width = _number(dimensions.get("width"), "Site width")
    height = _number(dimensions.get("height"), "Site height")
    cell = _number(dimensions.get("cell"), "Cell size")
    if min(width, height, cell) <= 0:
        raise ValueError("Site width, height, and cell size must be greater than zero.")
    cols, rows = max(1, width / cell), max(1, height / cell)
    if not all(isfinite(n) for n in (cols, rows)) or ceil(cols) * ceil(rows) > MAX_MODEL_CELLS:
        raise ValueError(f"Use a larger cell size or a smaller site to stay within {MAX_MODEL_CELLS:,} cells.")
    cols, rows = ceil(cols), ceil(rows)
    if existing is not None:
        centre, crs = existing.centre, existing.crs
    else:
        centre = dimensions.get("centre", [500000, 4800000])
        if not isinstance(centre, list) or len(centre) != 2:
            raise ValueError("The flat site's centre needs an easting and northing.")
        centre = [_number(value, "Site centre") for value in centre]
        crs = CRS.from_user_input(dimensions.get("crs", "EPSG:26917"))
        if not crs.is_projected or metric_crs(crs, *centre) != crs:
            raise ValueError("A flat site needs a projected coordinate system in metres.")
    # The requested dimensions are exact. The cell input is the maximum spacing.
    transform = from_origin(centre[0] - width / 2, centre[1] + height / 2, width / cols, height / rows)
    return Grid((rows, cols), transform, crs)


def resize_terrain(path: Path, dimensions: dict, source_path: Path | None = None) -> None:
    """Write a flat or resampled terrain in tiles, regardless of the source grid size."""
    with rasterio.Env(GDAL_CACHEMAX=64 * 1024 * 1024), ExitStack() as stack:
        source = stack.enter_context(rasterio.open(source_path, driver="GTiff")) if source_path else None
        grid = _custom_grid(dimensions, terrain_grids(source)[1] if source is not None else None)
        if source is None:
            flat = np.full((256, 256), _number(dimensions.get("elevation"), "Flat elevation"))
        else:
            reader = stack.enter_context(elevation_reader(source, grid))
        with rasterio.open(
            path, "w", driver="GTiff", dtype="float64", count=1, width=grid.width, height=grid.height,
            transform=grid.transform, crs=grid.crs, nodata=np.nan, compress="deflate", predictor=3,
            tiled=True, blockxsize=256, blockysize=256, BIGTIFF="IF_SAFER",
        ) as output:
            output.set_band_unit(1, "m")
            has_elevation = source is None
            for _, window in output.block_windows(1):
                if source is None:
                    values = flat[:int(window.height), :int(window.width)]
                else:
                    values, valid = read_elevations(reader, source, window=window)
                    has_elevation |= bool(valid.any())
                    values[~valid] = np.nan
                output.write(values, 1, window=window)
    if not has_elevation:
        raise ValueError("The resized area contains no valid elevations.")


def layer_preview(payload: object) -> dict:
    if not isinstance(payload, dict) or payload.get("layer") not in ("roads", "houses", "water", "blocking"):
        raise ValueError("Select a road, housing, water, or blocking layer.")
    layer = payload["layer"]
    crs = CRS.from_user_input(payload["crs"]) if isinstance(payload.get("crs"), str) else None
    if not crs or not crs.is_projected:
        raise ValueError("Load terrain before placing a map layer.")
    source_crs = payload.get("vectorCrs") or None
    if source_crs is not None and not isinstance(source_crs, str):
        raise ValueError("Enter a valid CRS for untagged maps.")
    plan = LocalPlan.parse(payload.get("plan"))
    types = {"Polygon", "MultiPolygon"}
    if layer == "roads":
        types.update(("LineString", "MultiLineString"))
    with TemporaryDirectory() as scratch:
        path = Path(scratch) / f"{layer}.geojson"
        write_vector(path, payload.get("source"), layer)
        features = []
        for identifier, geometry, properties in read_features(path, crs, source_crs, plan=plan):
            if geometry.geom_type not in types:
                raise ValueError(f"{identifier!r}: {geometry.geom_type} is unsupported for the {layer} layer.")
            features.append({
                "type": "Feature", "id": identifier,
                "geometry": mapping(geometry), "properties": properties,
            })
    return {
        "type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": crs.to_string()}},
        "features": features,
    }
