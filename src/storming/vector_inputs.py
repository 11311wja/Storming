"""Load GeoJSON feature collections and validate their declared coordinates."""

import json
from pathlib import Path

import numpy as np
from rasterio.crs import CRS
from rasterio.warp import transform as project_coordinates
from shapely import force_2d, get_coordinates, transform
from shapely.geometry import mapping, shape
from shapely.geometry.base import BaseGeometry

from .spatial import LocalPlan


def geometry_from_json(value: dict, label: str) -> BaseGeometry:
    if not isinstance(value, dict):
        raise ValueError(f"{label}: expected a GeoJSON geometry")
    try:
        geometry = force_2d(shape(value))
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError(f"{label}: malformed GeoJSON geometry") from error
    if geometry.is_empty or not np.isfinite(get_coordinates(geometry)).all() or not geometry.is_valid:
        raise ValueError(f"{label}: expected a nonempty, valid geometry with finite coordinates")
    return geometry


def read_features(
    path: Path, crs: CRS, unlabelled_crs: str | None = None, *, plan: LocalPlan | None = None
) -> list[tuple[str, BaseGeometry, dict]]:
    document = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
        raise ValueError(f"{path}: expected a GeoJSON FeatureCollection")
    if "crs" in document:
        if plan is not None:
            raise ValueError(f"{path}: local drawing mode requires a map without a named GeoJSON CRS")
        declared = document["crs"]
        try:
            name = declared["properties"]["name"]
            if declared["type"] != "name" or not isinstance(name, str):
                raise ValueError
        except (KeyError, ValueError, TypeError) as error:
            raise ValueError(f"{path}: expected a named GeoJSON CRS") from error
    else:
        name = unlabelled_crs or "EPSG:4326"
    source_crs = CRS.from_user_input(name) if plan is None else None

    def project(geometry: BaseGeometry, label: str) -> BaseGeometry:
        if plan is not None:
            aligned = transform(geometry, plan.project, interleaved=False)
        elif source_crs != crs:
            def convert(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
                if source_crs.is_geographic and ((np.abs(x) > 180).any() or (np.abs(y) > 90).any()):
                    raise ValueError(f"{label}: coordinates fall outside {source_crs}; check the map's CRS or drawing scale")
                new_x, new_y = project_coordinates(source_crs, crs, x, y)
                return np.asarray(new_x), np.asarray(new_y)

            aligned = transform(geometry, convert, interleaved=False)
        else:
            return geometry
        if not np.isfinite(get_coordinates(aligned)).all() or not aligned.is_valid:
            raise ValueError(f"{label}: invalid geometry after alignment; check the source CRS or local plan settings")
        return aligned

    features = document.get("features")
    if not isinstance(features, list):
        raise ValueError(f"{path}: expected a features array")
    result = []
    seen = set()
    for index, feature in enumerate(features, start=1):
        if not isinstance(feature, dict) or feature.get("type") != "Feature":
            raise ValueError(f"{path}: entry {index} is not a GeoJSON Feature")
        properties = feature.get("properties")
        properties = {} if properties is None else properties
        if not isinstance(properties, dict):
            raise ValueError(f"{path}: feature {index} has invalid properties")
        feature_id = str(feature.get("id", properties.get("id", index)))
        if feature_id in seen:
            raise ValueError(f"{path}: duplicate feature ID {feature_id!r}")
        seen.add(feature_id)
        label = f"{path}, feature {feature_id!r}"
        geometry = project(geometry_from_json(feature.get("geometry"), label), label)
        properties = properties.copy()
        if "centerline" in properties:
            centre = geometry_from_json(properties["centerline"], label + " centreline")
            properties["centerline"] = mapping(project(centre, label))
        if plan is not None and plan.widths_in_plan_units and type(properties.get("width")) in {int, float}:
            properties["width"] *= plan.metres_per_unit
        result.append((feature_id, geometry, properties))
    return result
