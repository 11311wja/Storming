"""Read and sample elevation rasters in their metric working grid."""

from contextlib import nullcontext
from dataclasses import dataclass
from math import hypot
from pathlib import Path

from affine import Affine
import numpy as np
from numpy.typing import ArrayLike, NDArray
import rasterio
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.errors import WindowError
from rasterio.features import geometry_window
from rasterio.io import DatasetReader
from rasterio.vrt import WarpedVRT
from rasterio.warp import calculate_default_transform
from rasterio.windows import Window
from shapely import intersects_xy
from shapely.geometry.base import BaseGeometry

from .spatial import elevation_factor, metric_crs


@dataclass(frozen=True)
class Grid:
    shape: tuple[int, int]
    transform: Affine
    crs: CRS
    pixel_interpretation: str = "Area"

    def xy(self, rows: ArrayLike, cols: ArrayLike) -> tuple[NDArray, NDArray]:
        return self.transform * (np.asarray(cols) + 0.5, np.asarray(rows) + 0.5)

    def cells_in(self, geometry: BaseGeometry) -> tuple[NDArray, NDArray]:
        """Return cells whose centres are covered by the geometry."""
        try:
            window = geometry_window(self, [geometry])
        except WindowError:
            return np.empty(0, dtype=np.intp), np.empty(0, dtype=np.intp)
        row_start = int(window.row_off)
        row_end = row_start + int(window.height)
        col_start = int(window.col_off)
        columns = np.arange(col_start, col_start + int(window.width))
        rows_inside, cols_inside = [], []
        for start in range(row_start, row_end, 256):
            rows = np.arange(start, min(row_end, start + 256))
            x, y = self.xy(rows[:, None], columns[None, :])
            local_rows, local_cols = np.nonzero(intersects_xy(geometry, x, y))
            rows_inside.append(rows[local_rows])
            cols_inside.append(columns[local_cols])
        return np.concatenate(rows_inside), np.concatenate(cols_inside)

    @property
    def height(self) -> int:
        return self.shape[0]

    @property
    def width(self) -> int:
        return self.shape[1]

    @property
    def centre(self) -> tuple[float, float]:
        return self.transform * (self.width / 2, self.height / 2)

    @property
    def cell_size(self) -> tuple[float, float]:
        affine = self.transform
        return hypot(affine.a, affine.d), hypot(affine.b, affine.e)

    @property
    def corners(self) -> tuple[tuple[float, float], ...]:
        corners = ((0, 0), (0, self.height), (self.width, self.height), (self.width, 0))
        return tuple(self.transform * point for point in corners)

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        x, y = zip(*self.corners)
        return min(x), min(y), max(x), max(y)

    def for_display(self, max_side: int) -> "Grid":
        longest_side = max(self.shape)
        if longest_side <= max_side:
            return self
        rows, cols = ((size * max_side + longest_side - 1) // longest_side for size in self.shape)
        return Grid(
            (rows, cols), self.transform * Affine.scale(self.width / cols, self.height / rows),
            self.crs, self.pixel_interpretation,
        )


def terrain_grids(source: DatasetReader, normalize: bool = True) -> tuple[Grid, Grid]:
    """Return the native and working grid without reading any elevation cells."""
    if source.driver != "GTiff" or source.count != 1:
        raise ValueError("Choose a single-band elevation GeoTIFF.")
    crs = source.crs
    if not crs or not (crs.is_projected or crs.is_geographic):
        raise ValueError("The elevation GeoTIFF must declare a geographic or projected coordinate system.")
    elevation_factor(source.units[0])
    if np.issubdtype(np.dtype(source.dtypes[0]), np.complexfloating):
        raise ValueError("Elevations must be real numbers.")
    if source.transform.is_degenerate or not np.isfinite(source.transform[:6]).all():
        raise ValueError("The GeoTIFF must have an invertible affine transform.")
    native = Grid(source.shape, source.transform, crs, source.tags().get("AREA_OR_POINT", "Area"))
    working_crs = metric_crs(crs, *native.centre) if normalize else crs
    if working_crs == crs:
        return native, native
    transform, width, height = calculate_default_transform(crs, working_crs, source.width, source.height, *source.bounds)
    return native, Grid((height, width), transform, working_crs, native.pixel_interpretation)


def elevation_reader(source: DatasetReader, target: Grid):
    """Read the target grid on demand, with a bounded GDAL warp buffer."""
    if source.crs == target.crs and source.transform == target.transform and source.shape == target.shape:
        return nullcontext(source)
    return WarpedVRT(
        source, crs=target.crs, transform=target.transform, width=target.width, height=target.height,
        resampling=Resampling.bilinear, dtype="float64", nodata=np.nan, warp_mem_limit=64,
    )


def read_elevations(
    reader: DatasetReader | WarpedVRT, source: DatasetReader, *, window: Window | None = None,
    out_shape: tuple[int, int] | None = None,
) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    elevation = reader.read(1, window=window, out_shape=out_shape, out_dtype="float64", resampling=Resampling.bilinear)
    valid = reader.read_masks(1, window=window, out_shape=out_shape).astype(bool)
    elevation *= source.scales[0]
    elevation += source.offsets[0]
    valid &= np.isfinite(elevation)
    factor = elevation_factor(source.units[0])
    if factor != 1:
        np.multiply(elevation, factor, out=elevation, where=valid)
        valid &= np.isfinite(elevation)
    return elevation, valid


@dataclass(frozen=True)
class Terrain:
    grid: Grid
    elevation: NDArray[np.float64]
    valid: NDArray[np.bool_]
    source_grid: Grid | None = None

    @classmethod
    def load(cls, path: Path, *, normalize: bool = True, max_cells: int | None = None) -> "Terrain":
        with rasterio.Env(GDAL_CACHEMAX=64 * 1024 * 1024), rasterio.open(path, driver="GTiff") as source:
            native, working = terrain_grids(source, normalize)
            if max_cells is not None and working.width * working.height > max_cells:
                raise ValueError(
                    f"This terrain has {working.width * working.height:,} cells. "
                    f"Use Site dimensions to bring it within {max_cells:,} cells before running."
                )
            with elevation_reader(source, working) as reader:
                elevation, valid = read_elevations(reader, source)
        if not valid.any():
            raise ValueError("The elevation raster needs valid, finite terrain cells.")
        return cls(working, elevation, valid, native if working is not native else None)

    def sample(self, x: ArrayLike, y: ArrayLike) -> NDArray[np.float64]:
        """Bilinearly interpolate valid neighbours, with no extrapolation past the raster."""
        col, row = ~self.grid.transform * (np.asarray(x), np.asarray(y))
        inside = (row >= 0) & (row <= self.grid.height) & (col >= 0) & (col <= self.grid.width)
        col = np.clip(col - 0.5, 0, self.grid.width - 1)
        row = np.clip(row - 0.5, 0, self.grid.height - 1)
        c0, r0 = np.floor(col).astype(np.intp), np.floor(row).astype(np.intp)
        c1, r1 = np.minimum(c0 + 1, self.grid.width - 1), np.minimum(r0 + 1, self.grid.height - 1)
        fx, fy = col - c0, row - r0
        weight_sum = np.zeros_like(col)
        elevation_sum = np.zeros_like(col)
        for r, c, weight in (
            (r0, c0, (1 - fx) * (1 - fy)), (r0, c1, fx * (1 - fy)),
            (r1, c0, (1 - fx) * fy), (r1, c1, fx * fy),
        ):
            use = inside & self.valid[r, c]
            weight_sum += np.where(use, weight, 0)
            elevation_sum += np.where(use, self.elevation[r, c], 0) * weight
        return np.divide(
            elevation_sum, weight_sum, out=np.full_like(col, np.nan), where=weight_sum > 0
        )
