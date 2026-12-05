"""Prepare a bounded, georeferenced elevation grid for the browser."""

import numpy as np

from .terrain import Grid, Terrain


PREVIEW_SIDE = 360


def display_payload(grid: Grid, preview: Grid, elevation: np.ndarray, valid: np.ndarray) -> dict:
    values = [round(float(z), 2) if keep else None for z, keep in zip(elevation.flat, valid.flat)]
    measured = [z for z in values if z is not None]
    return {
        "crs": grid.crs.to_string(),
        "transform": list(preview.transform[:6]),
        "cols": preview.width,
        "rows": preview.height,
        "gridCols": grid.width,
        "gridRows": grid.height,
        "bounds": grid.bounds,
        "centre": grid.centre,
        "cellSize": grid.cell_size,
        "elevationRange": [min(measured), max(measured)] if measured else None,
        "elevations": values,
    }


def display_terrain(terrain: Terrain) -> dict:
    grid = terrain.grid
    preview = grid.for_display(PREVIEW_SIDE)
    rows = ((np.arange(preview.height) + 0.5) * grid.height / preview.height).astype(np.intp)
    cols = ((np.arange(preview.width) + 0.5) * grid.width / preview.width).astype(np.intp)
    view = np.ix_(rows, cols)
    return display_payload(grid, preview, terrain.elevation[view], terrain.valid[view])
