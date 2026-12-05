"""Load GeoJSON feature collections and validate their declared coordinates."""

import json
from pathlib import Path

from rasterio.crs import CRS
from shapely import force_2d, get_coordinates
from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry
import numpy as np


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
    path: Path, crs: CRS, unlabelled_crs: str | None = None
) -> list[tuple[str, BaseGeometry, dict]]:
    document = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(document, dict) or document.get("type") != "FeatureCollection":
        raise ValueError(f"{path}: expected a GeoJSON FeatureCollection")
    if "crs" in document:
        declared = document["crs"]
        try:
            name = declared["properties"]["name"]
            if declared["type"] != "name" or not isinstance(name, str):
                raise ValueError
        except (KeyError, ValueError, TypeError) as error:
            raise ValueError(f"{path}: expected a named GeoJSON CRS") from error
    else:
        name = unlabelled_crs or "EPSG:4326"
    if CRS.from_user_input(name) != crs:
        raise ValueError(f"{path}: vector CRS {name} does not match elevation CRS {crs}")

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
        result.append((feature_id, geometry_from_json(feature.get("geometry"), label), properties))
    return result
