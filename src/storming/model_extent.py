"""Prepare the elevation window needed for an edit or a drainage study."""

from math import ceil, floor, sqrt

from affine import Affine
import numpy as np
import rasterio
from shapely.geometry import Polygon, box

from .ontario import OntarioSite, download_terrain, terrain_source
from .terrain import Grid, elevation_reader, read_elevations, terrain_grids
from .vector_inputs import read_features


def design_extent(crs, road_path, options):
    """Use the editing layers in their model CRS, including imported drawings."""
    vector_crs = options["vector_crs"]
    bounds = []
    for _, geometry, properties in read_features(road_path, crs, vector_crs, plan=options["road_plan"]):
        width = properties.get("width")
        pad = width / 2 if type(width) in (float, int) and 0 < width < 1000 else 1
        left, bottom, right, top = geometry.bounds
        bounds.append((left - pad, bottom - pad, right + pad, top + pad))
    for key, path in options["area_paths"].items():
        plan = options["area_plans"].get(key)
        bounds.extend(geometry.bounds for _, geometry, _ in read_features(path, crs, vector_crs, plan=plan))
    if bounds:
        left, bottom, right, top = zip(*bounds)
        return box(min(left), min(bottom), max(right), max(top))
    return None


def working_dem(path, target, location, roads, options, *, study=None, max_cells=None):
    """Fetch a local Ontario window while preserving source elevations in its overlap."""
    source_name = terrain_source(location)
    road_extent = study.buffer(15).envelope if study is not None else None
    if source_name is None:
        return path, road_extent
    with rasterio.open(path) as source:
        _, original = terrain_grids(source)
    area = study if study is not None else design_extent(original.crs, roads, options)
    if area is None:
        return path, road_extent
    if max_cells is None:
        max_cells = options["max_cells"]
    native = Polygon(original.corners)

    def pixel_extent(geometry):
        left, bottom, right, top = geometry.bounds
        inverse = ~original.transform
        x, y = zip(*(inverse * point for point in ((left, bottom), (left, top), (right, bottom), (right, top))))
        return floor(min(x)), floor(min(y)), ceil(max(x)), ceil(max(y))

    c0, r0, c1, r1 = pixel_extent(area)
    if native.covers(area) and (c1 - c0) * (r1 - r0) <= max_cells:
        return path, road_extent
    area = area.buffer(18).envelope
    c0, r0, c1, r1 = pixel_extent(area)
    width, height = c1 - c0, r1 - r0
    # Align to the original grid unless the selected area needs a coarser DEM.
    factor = max(1, ceil(sqrt(width * height / max_cells)), ceil(max(width, height) / 1600))
    while ceil(width / factor) * ceil(height / factor) > max_cells:
        factor += 1
    grid = Grid((ceil(height / factor), ceil(width / factor)),
                original.transform * Affine.translation(c0, r0) * Affine.scale(factor), original.crs)
    if max(grid.bounds[2] - grid.bounds[0], grid.bounds[3] - grid.bounds[1]) > 8000:
        return path, native
    request = OntarioSite.extent(grid.crs.to_string(), grid.bounds, max(grid.shape), maximum=8000)
    downloaded = target.with_name("ontario-elevation.tif")
    download_terrain(request, downloaded, source_name=source_name)
    with rasterio.open(downloaded) as patch, elevation_reader(patch, grid) as reader:
        elevation, valid = read_elevations(reader, patch)
    with rasterio.open(path) as source, elevation_reader(source, grid) as reader:
        existing, keep = read_elevations(reader, source)
    elevation[keep] = existing[keep]
    valid |= keep
    elevation[~valid] = np.nan
    with rasterio.open(target, "w", driver="GTiff", count=1, dtype="float64",
                       width=grid.width, height=grid.height, transform=grid.transform,
                       crs=grid.crs, nodata=np.nan, compress="deflate") as output:
        output.write(elevation, 1)
        output.set_band_unit(1, "m")
    return target, road_extent
