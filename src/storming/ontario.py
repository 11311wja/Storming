"""Search Ontario locations and request ground elevation around a selected site."""

from dataclasses import dataclass
from functools import lru_cache
import json
from math import ceil, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import rasterio
from rasterio.errors import RasterioError
from rasterio.warp import transform


GEOCODER = "https://geolocator.api.geo.ca/"
IMAGE_SERVICES = "https://ws.geoservices.lrc.gov.on.ca/arcgis5/rest/services/Elevation"
DEFAULT_SITE_SIZE = 600
# Broad search limits. The provincial raster determines actual coverage.
ONTARIO_BOUNDS = (-95.2, 41.6, -74.2, 57.0)
MAX_EXPORT_SIDE = 1600
MAX_RESPONSE = 20 * 1024 * 1024


@dataclass(frozen=True)
class ElevationSource:
    name: str
    service: str
    catalogue: str
    cell_size: int


SOURCES = (
    ElevationSource(
        "Ontario LiDAR terrain", "Ontario_DTM_LidarDerived",
        "https://data.ontario.ca/dataset/ontario-digital-terrain-model-lidar-derived", 1,
    ),
    ElevationSource(
        "Ontario Provincial DEM", "Ontario_Provincial_DEM",
        "https://data.ontario.ca/dataset/provincial-digital-elevation-model", 30,
    ),
)


def _fetch(url: str, params: dict, limit: int) -> bytes:
    request = Request(f"{url}?{urlencode(params)}", headers={"User-Agent": "Storming terrain workspace/0.1"})
    with urlopen(request, timeout=14) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("The data service returned a response larger than expected.")
    return body


def _ontario(lng: float, lat: float) -> bool:
    west, south, east, north = ONTARIO_BOUNDS
    return west <= lng <= east and south <= lat <= north


@lru_cache(maxsize=128)
def _search(query: str) -> tuple[dict, ...]:
    try:
        data = json.loads(_fetch(GEOCODER, {"q": query, "lang": "en", "keys": "geonames,nominatim,locate"}, 512 * 1024))
        if not isinstance(data, list):
            raise ValueError("Unexpected location response")
    except (OSError, URLError, ValueError) as error:
        raise ValueError("Ontario location search is unavailable right now. Try again or enter latitude, longitude.") from error

    results = []
    seen = set()
    for match in data:
        if not isinstance(match, dict):
            continue
        name, province, lat, lng = (match.get(key) for key in ("name", "province", "lat", "lng"))
        if not isinstance(name, str) or not (
            type(lat) in (int, float) and type(lng) in (int, float) and _ontario(lng, lat)
        ):
            continue
        if province not in ("Ontario", "ON"):
            continue
        key = (round(lat, 4), round(lng, 4))
        if key in seen:
            continue
        seen.add(key)
        results.append({"name": name, "category": match.get("category") or "Ontario", "lat": lat, "lng": lng})
        if len(results) == 6:
            break
    return tuple(results)


def find_places(query: object) -> list[dict]:
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 200:
        raise ValueError("Enter an Ontario address, place name, or latitude and longitude.")
    query = " ".join(query.split())
    parts = query.split(",")
    if len(parts) == 2:
        try:
            lat, lng = map(float, parts)
        except ValueError:
            pass
        else:
            if not _ontario(lng, lat):
                raise ValueError("Enter coordinates in Ontario as latitude, longitude.")
            return [{"name": f"{lat:.5f}, {lng:.5f}", "category": "Coordinates", "lat": lat, "lng": lng}]
    return list(_search(query))


def _site_number(value: object, low: float, high: float, message: str) -> float:
    if type(value) not in (int, float) or not isfinite(value) or not low <= value <= high:
        raise ValueError(message)
    return float(value)


@dataclass(frozen=True)
class OntarioSite:
    name: str
    crs: int
    centre: tuple[float, float]
    width: float
    height: float
    minimum_cell: float = 1

    @classmethod
    def extent(cls, crs, bounds, side, *, maximum=48_000):
        if crs not in ("EPSG:26915", "EPSG:26916", "EPSG:26917", "EPSG:26918"):
            raise ValueError("The continuous elevation map is available for Ontario locations.")
        if not isinstance(bounds, (tuple, list)) or len(bounds) != 4:
            raise ValueError("Choose a valid map extent.")
        left, bottom, right, top = (
            _site_number(value, -1e7, 1e7, "Choose a valid map extent.") for value in bounds
        )
        width, height = right - left, top - bottom
        if min(width, height) <= 0 or max(width, height) > maximum:
            raise ValueError("Zoom in to see surrounding elevation.")
        x, y = (left + right) / 2, (bottom + top) / 2
        lng, lat = transform(crs, "EPSG:4326", [x], [y])
        if not _ontario(lng[0], lat[0]):
            raise ValueError("This view is outside the Ontario elevation coverage.")
        return cls("Ontario elevation", int(crs.split(":")[1]), (x, y), width, height, max(width, height) / side)

    @classmethod
    def from_request(cls, payload: object) -> "OntarioSite":
        if not isinstance(payload, dict):
            raise ValueError("Select an Ontario location.")
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 255:
            raise ValueError("Enter a site name.")
        if "viewCentre" in payload:
            centre, crs_code = payload["viewCentre"], payload.get("crs")
            if not isinstance(centre, list) or len(centre) != 2 or crs_code not in (
                "EPSG:26915", "EPSG:26916", "EPSG:26917", "EPSG:26918",
            ):
                raise ValueError("Open an Ontario location before recentering the area.")
            x = _site_number(centre[0], -1e7, 1e7, "Choose a map centre in Ontario.")
            y = _site_number(centre[1], -1e7, 1e7, "Choose a map centre in Ontario.")
            longitudes, latitudes = transform(crs_code, "EPSG:4326", [x], [y])
            lng, lat = longitudes[0], latitudes[0]
        else:
            lat = _site_number(payload.get("lat"), -90, 90, "Select an Ontario search result.")
            lng = _site_number(payload.get("lng"), -180, 180, "Select an Ontario search result.")
        if not _ontario(lng, lat):
            raise ValueError("Choose a location in Ontario.")
        # Work in the local NAD83 UTM zone so site dimensions are in metres.
        epsg = 26900 + int((lng + 180) // 6) + 1
        x, y = transform("EPSG:4326", f"EPSG:{epsg}", [lng], [lat])
        width, height = (
            _site_number(payload.get(key, DEFAULT_SITE_SIZE), 50, 8000, "Choose site dimensions from 50 to 8,000 m.")
            for key in ("width", "height")
        )
        cell = _site_number(payload.get("cell", 1), 0.01, 500, "Choose a grid spacing from 0.01 to 500 m.")
        return cls(name.strip(), epsg, (x[0], y[0]), width, height, cell)

    def export_parameters(self, source: ElevationSource) -> dict:
        cell = max(self.minimum_cell, source.cell_size, self.width / MAX_EXPORT_SIDE, self.height / MAX_EXPORT_SIDE)
        x, y = self.centre
        bounds = (x - self.width / 2, y - self.height / 2, x + self.width / 2, y + self.height / 2)
        return {
            "bbox": ",".join(f"{value:.4f}" for value in bounds), "bboxSR": self.crs, "imageSR": self.crs,
            "size": f"{ceil(self.width / cell)},{ceil(self.height / cell)}",
            "format": "tiff", "pixelType": "F32", "interpolation": "RSP_BilinearInterpolation",
            "adjustAspectRatio": "false", "f": "image",
        }


def _coverage(path: Path, site: OntarioSite, params: dict) -> float:
    with rasterio.open(path, "r+", driver="GTiff") as raster:
        dimensions = tuple(map(int, params["size"].split(",")))
        bounds = tuple(map(float, params["bbox"].split(",")))
        if (
            raster.count != 1 or raster.crs is None or raster.crs.to_epsg() != site.crs
            or (raster.width, raster.height) != dimensions
            or not np.allclose(raster.bounds, bounds, atol=0.05, rtol=0)
        ):
            raise ValueError("Unexpected elevation grid from the Ontario service.")
        elevation = raster.read(1, masked=True)
        # ArcGIS exports can leave the Float32 NoData sentinel untagged.
        valid = ~np.ma.getmaskarray(elevation) & np.isfinite(elevation.data) & (np.abs(elevation.data) < 10_000)
        if valid.any() and not valid.all():
            elevation.data[~valid] = np.nan
            raster.nodata = np.nan
            raster.write(elevation.data, 1)
        return float(np.count_nonzero(valid) / elevation.size)


def terrain_source(location):
    source = location.get("source") if isinstance(location, dict) else None
    return source.get("name") if isinstance(source, dict) else None


def download_terrain(site: OntarioSite, destination: Path, *, source_name: str | None = None) -> dict:
    """Keep a single source per site so elevations from different datums are never mixed."""
    best = None
    failures = 0
    sources = [source for source in SOURCES if source_name is None or source.name == source_name]
    if not sources:
        raise ValueError("Choose the Ontario location again to load its elevation data.")
    with TemporaryDirectory(dir=destination.parent) as scratch:
        for source in sources:
            tile = Path(scratch) / f"{source.service}.tif"
            try:
                params = site.export_parameters(source)
                body = _fetch(f"{IMAGE_SERVICES}/{source.service}/ImageServer/exportImage", params, MAX_RESPONSE)
                tile.write_bytes(body)
                coverage = _coverage(tile, site, params)
            except (OSError, URLError, ValueError, RasterioError):
                failures += 1
                continue
            if coverage > 0 and (best is None or coverage > best[0]):
                best = (coverage, tile, source)
                if coverage >= 0.995:
                    break
        if best is None:
            if failures == len(sources):
                raise ValueError("Ontario elevation services could not supply this tile. Try again or import a GeoTIFF.")
            raise ValueError("There is no usable elevation for this area. Try a nearby Ontario location.")
        coverage, tile, source = best
        tile.replace(destination)
    return {"name": source.name, "url": source.catalogue, "coverage": round(coverage, 4)}
