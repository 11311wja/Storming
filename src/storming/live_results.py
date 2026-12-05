"""Summarize the fitted road surface for the editor without exporting a run."""

import json

import numpy as np

from .file_pipeline import SiteModel
from .rasterization import CellType
from .terrain_display import PREVIEW_SIDE
from .visualization import build_view


def comparison(model: SiteModel) -> dict:
    terrain, result = model.terrain, model.result
    grid = terrain.grid
    display = grid.for_display(PREVIEW_SIDE)
    fill = np.zeros(display.height * display.width)
    cut = np.zeros_like(fill)
    both = result.raster
    classes = both.classification.ravel()
    original = terrain.elevation.ravel()
    modified = both.elevation.ravel()
    block_size = 256 * 1024
    for start in range(0, classes.size, block_size):
        indices = np.flatnonzero(classes[start:start + block_size] == CellType.ROAD) + start
        if not indices.size:
            continue
        delta = modified[indices] - original[indices]
        rows, cols = np.divmod(indices, grid.width)
        pixels = (rows * display.height // grid.height) * display.width + cols * display.width // grid.width
        np.maximum.at(fill, pixels, delta)
        np.maximum.at(cut, pixels, -delta)
    signed = np.where(fill >= cut, fill, -cut)
    changes = np.flatnonzero(np.abs(signed) >= 0.005)
    figure = build_view(terrain, both, model.roads, model.houses, result.profiles, preview=True)
    return {
        "figure": json.loads(figure.to_json()),
        "overlay": {
            "rows": display.height, "cols": display.width, "transform": list(display.transform[:6]),
            "indices": changes.tolist(), "values": signed[changes].round(3).tolist(),
        },
        "metrics": {
            "maxCut": round(float(cut.max()), 3), "maxFill": round(float(fill.max()), 3),
            "maxGrade": max((road["max_abs_grade"] for road in result.report["roads"]), default=None),
        },
    }
