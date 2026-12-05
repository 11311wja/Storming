"""Read polygon layers that classify terrain without changing its elevation."""

from dataclasses import dataclass
from pathlib import Path

from rasterio.crs import CRS
from shapely.geometry.base import BaseGeometry

from .spatial import LocalPlan
from .vector_inputs import read_features


@dataclass(frozen=True)
class Area:
    id: str
    footprint: BaseGeometry


def load_areas(
    path: Path, crs: CRS, source_crs: str | None, *, label: str, plan: LocalPlan | None = None,
) -> list[Area]:
    areas = []
    for identifier, geometry, _ in read_features(path, crs, source_crs, plan=plan):
        if geometry.geom_type not in {"Polygon", "MultiPolygon"}:
            raise ValueError(f"{label} {identifier!r} must be a polygon.")
        areas.append(Area(identifier, geometry))
    return areas
