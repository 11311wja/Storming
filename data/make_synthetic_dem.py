"""Recreate the packaged 120 × 120 synthetic elevation raster."""

from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin


def main() -> None:
    row, col = np.mgrid[:120, :120]
    x = col + 0.5
    y = 119.5 - row
    elevation = (
        105 + 0.025 * x - 0.03 * y
        + 3.5 * np.exp(-((x - 62)**2 + (y - 71)**2) / (2 * 17**2))
        + 0.35 * np.sin(x / 3.5 + y / 8.0)
    ).astype("float32")
    directory = Path(__file__).resolve().parent / "synthetic"
    with rasterio.open(
        directory / "dem.tif", mode="w", driver="GTiff", width=120, height=120,
        count=1, dtype="float32", crs="EPSG:32613", transform=from_origin(500000, 4400120, 1, 1),
        compress="deflate",
    ) as dataset:
        dataset.write(elevation, 1)
        dataset.set_band_unit(1, "m")


if __name__ == "__main__":
    main()
