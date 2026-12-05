"""Read and sample the original terrain in its native affine grid."""

from dataclasses import dataclass
from pathlib import Path

from affine import Affine
import numpy as np
from numpy.typing import ArrayLike, NDArray
import rasterio
from rasterio.crs import CRS
from rasterio.errors import WindowError
from rasterio.features import geometry_window
from shapely import intersects_xy
from shapely.geometry.base import BaseGeometry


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


@dataclass(frozen=True)
class Terrain:
    grid: Grid
    elevation: NDArray[np.float64]
    valid: NDArray[np.bool_]

    @classmethod
    def load(cls, path: Path) -> "Terrain":
        with rasterio.open(path) as source:
            if source.driver != "GTiff" or source.count != 1:
                raise ValueError("The elevation input must be a single-band GeoTIFF")
            crs = source.crs
            if not crs or not crs.is_projected or not np.isclose(crs.linear_units_factor[1], 1.0):
                raise ValueError("The elevation GeoTIFF must use a projected CRS with metre units")
            if source.units[0] and source.units[0].strip().lower() not in {
                "m", "metre", "meter", "metres", "meters",
            }:
                raise ValueError(f"Expected metre elevations, found {source.units[0]!r}")
            if np.issubdtype(np.dtype(source.dtypes[0]), np.complexfloating):
                raise ValueError("Elevations must be real numbers")
            if source.transform.is_degenerate or not np.isfinite(source.transform[:6]).all():
                raise ValueError("The GeoTIFF must have an invertible affine transform")
            grid = Grid(source.shape, source.transform, crs, source.tags().get("AREA_OR_POINT", "Area"))
            elevation = source.read(1, out_dtype="float64") * source.scales[0] + source.offsets[0]
            valid = (source.read_masks(1) != 0) & np.isfinite(elevation)
        return cls(grid, elevation, valid)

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
