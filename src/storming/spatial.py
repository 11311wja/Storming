"""Georeference local drawing coordinates and choose a metric working CRS."""

from dataclasses import dataclass, fields
from math import cos, isfinite, radians, sin

from numpy.typing import NDArray
from rasterio.crs import CRS
from rasterio.warp import transform


@dataclass(frozen=True)
class LocalPlan:
    metres_per_unit: float
    easting: float
    northing: float
    x: float = 0.0
    y: float = 0.0
    rotation: float = 0.0
    y_down: bool = False
    widths_in_plan_units: bool = True

    @classmethod
    def parse(cls, value: object) -> "LocalPlan | None":
        if value is None:
            return None
        if not isinstance(value, dict) or value.keys() - {field.name for field in fields(cls)}:
            raise ValueError("Invalid local plan alignment settings.")
        try:
            return cls(**value)
        except TypeError as error:
            raise ValueError("A local plan needs metres per unit and a matching terrain easting and northing.") from error

    def __post_init__(self) -> None:
        for name in ("metres_per_unit", "easting", "northing", "x", "y", "rotation"):
            value = getattr(self, name)
            if type(value) not in {int, float} or not isfinite(value):
                raise ValueError(f"Local plan {name} must be a finite number.")
        if self.metres_per_unit <= 0:
            raise ValueError("Metres per drawing unit must be positive.")
        if type(self.y_down) is not bool or type(self.widths_in_plan_units) is not bool:
            raise ValueError("Local plan axis and width options must be true or false.")

    def project(self, x: NDArray, y: NDArray) -> tuple[NDArray, NDArray]:
        along_x = (x - self.x) * self.metres_per_unit
        along_y = (y - self.y) * self.metres_per_unit * (-1 if self.y_down else 1)
        angle = radians(self.rotation)
        return (
            self.easting + cos(angle) * along_x - sin(angle) * along_y,
            self.northing + sin(angle) * along_x + cos(angle) * along_y,
        )


def metric_crs(crs: CRS, x: float, y: float) -> CRS:
    if crs.is_projected and abs(crs.linear_units_factor[1] - 1) < 1e-9 and crs.to_epsg() != 3857:
        return crs
    longitudes, latitudes = transform(crs, CRS.from_epsg(4326), [x], [y])
    longitude, latitude = longitudes[0], latitudes[0]
    if not isfinite(longitude) or not isfinite(latitude):
        raise ValueError("The terrain centre is outside its declared CRS.")
    if latitude > 84 or latitude < -80:
        raise ValueError("For polar terrain, supply a projected terrain CRS in metres.")
    zone = max(1, min(60, int((longitude + 180) // 6) + 1))
    return CRS.from_epsg((32600 if latitude >= 0 else 32700) + zone)


def elevation_factor(unit: str | None) -> float:
    name = (unit or "m").strip().lower()
    if name in {"m", "metre", "meter", "metres", "meters"}:
        return 1.0
    if name in {"ft", "foot", "feet", "international foot", "international feet"}:
        return 0.3048
    if name in {"us-ft", "ftus", "us survey foot", "us survey feet"}:
        return 1200 / 3937
    raise ValueError(f"Unsupported elevation unit {unit!r}. Use metres, feet, or US survey feet.")
