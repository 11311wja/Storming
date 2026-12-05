"""Read and write an aligned NumPy terrain archive without pickled objects."""

import json
from pathlib import Path

from affine import Affine
import numpy as np
from numpy.typing import NDArray
from rasterio.crs import CRS

from .rasterization import CELL_TYPES, RasterizedTerrain
from .terrain import Grid, Terrain


def save_map(path: Path, terrain: Terrain, result: RasterizedTerrain) -> None:
    metadata = {
        "format_version": 1,
        "transform": list(terrain.grid.transform[:6]),
        "crs_wkt": terrain.grid.crs.to_wkt(),
        "pixel_interpretation": terrain.grid.pixel_interpretation,
        "elevation_unit": "m",
        "class_labels": CELL_TYPES,
    }
    with path.open("wb") as output:
        np.savez_compressed(
            output, elevation=result.elevation, classification=result.classification,
            valid=terrain.valid, metadata=np.array(json.dumps(metadata)),
        )


def load_map(path: Path) -> tuple[Terrain, NDArray[np.uint8], dict[int, str | None]]:
    with np.load(path, allow_pickle=False) as data:
        metadata = json.loads(data["metadata"].item())
        if metadata["format_version"] != 1:
            raise ValueError(f"Unsupported terrain archive version: {metadata['format_version']}")
        elevation, classification, valid = data["elevation"], data["classification"], data["valid"]
    if (
        elevation.ndim != 2 or elevation.shape != classification.shape or elevation.shape != valid.shape
        or elevation.dtype != np.float64 or classification.dtype != np.uint8 or valid.dtype != np.bool_
    ):
        raise ValueError("Terrain archive layers must have matching 2D shapes and documented dtypes")
    grid = Grid(
        elevation.shape, Affine(*metadata["transform"]),
        CRS.from_wkt(metadata["crs_wkt"]), metadata["pixel_interpretation"],
    )
    return Terrain(grid, elevation, valid), classification, {
        int(code): label for code, label in metadata["class_labels"].items()
    }
