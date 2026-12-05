"""Run the local paste-and-rerun interface on the loopback address."""

import argparse
from contextlib import nullcontext
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import json
from pathlib import Path
import re
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from rasterio.errors import RasterioError
from shapely.affinity import scale, translate
from shapely.errors import ShapelyError
from shapely.geometry import mapping, shape

from .config import Config
from .editor_inputs import MAX_MODEL_CELLS, TerrainResolver, terrain_input, write_dem, write_vector
from .editor_preview import layer_preview, preview_terrain, resize_terrain
from .file_pipeline import run_files
from .rasterization import AREA_TYPES
from .road_optimization import OptimizationError
from .spatial import LocalPlan


MAX_REQUEST_BYTES = 24 * 1024 * 1024
MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
RUN_ID = re.compile(r"[0-9a-f]{32}")
RESULT_ROUTE = re.compile(r"/runs/([0-9a-f]{32})/([^/]+)")
STORED_ROUTE = re.compile(r"/api/runs/([0-9a-f]{32})")
EXAMPLES = {
    "/api/example": ("real", "neighborhood"),
    "/api/examples/boulder": ("real", "neighborhood"),
    "/api/examples/oakville": ("oakville", "oakville"),
    "/api/examples/oakville-drawing": ("oakville", "oakville"),
}
EXAMPLE_TERRAIN = {terrain_dir for terrain_dir, _ in EXAMPLES.values()}
ASSETS = {
    "/": ("editor.html", "text/html; charset=utf-8"),
    "/assets/explorer.css": ("explorer.css", "text/css; charset=utf-8"),
    "/assets/editor.css": ("editor.css", "text/css; charset=utf-8"),
    "/assets/editor.js": ("editor.js", "text/javascript; charset=utf-8"),
    "/assets/workspace-map.js": ("workspace-map.js", "text/javascript; charset=utf-8"),
}
OUTPUT_TYPES = {
    "explorer.html": "text/html; charset=utf-8",
    "validation.html": "text/html; charset=utf-8",
    "explorer-data.js": "text/javascript; charset=utf-8",
    "validation-data.js": "text/javascript; charset=utf-8",
    "report.json": "application/json; charset=utf-8",
    "terrain.npz": "application/octet-stream",
    "dem.tif": "image/tiff",
    "roads.geojson": "application/geo+json",
    "houses.geojson": "application/geo+json",
    "water.geojson": "application/geo+json",
    "blocking.geojson": "application/geo+json",
}
RESULT_ASSETS = {
    "explorer.css": "text/css; charset=utf-8",
    "explorer.js": "text/javascript; charset=utf-8",
    "validation.js": "text/javascript; charset=utf-8",
}
SHARED_ROUTE = re.compile(r"/runs/assets/([^/]+)")
PLOTLY_ASSET = re.compile(r"plotly-[0-9]+\.[0-9]+\.[0-9]+(?:[-.][a-zA-Z0-9.-]+)?\.min\.js")


def _summary(run_id: str, report: dict) -> dict:
    return {
        "id": run_id,
        "roadCells": report["road_cells"],
        "skippedRoads": len(report.get("roads_outside_terrain", ())),
        "waterCells": report.get("water_cells", 0),
        "blockingCells": report.get("blocking_cells", 0),
        "junctions": len(report["junctions"]),
        "houses": len(report["houses"]),
        "skippedHouses": len(report.get("housing_without_terrain", ())),
        "edgeJumps": len(report["road_edges"]["significant_jumps"]),
        "alignment": report.get("alignment"),
    }


def run_scenario(output: Path, payload: object, resolve: TerrainResolver | None = None) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Expected the terrain, roads, and housing inputs.")
    vector_crs = payload.get("vectorCrs") or None
    if vector_crs is not None and not isinstance(vector_crs, str):
        raise ValueError("Enter a valid CRS for untagged road and housing maps.")
    config = Config.from_values(payload.get("config", {}))
    road_plan = LocalPlan.parse(payload.get("roadPlan"))
    house_plan = LocalPlan.parse(payload.get("housePlan"))
    profiles = payload.get("roadProfiles", {})
    if not isinstance(profiles, dict) or any(not isinstance(mode, str) for mode in profiles.values()):
        raise ValueError("Expected a profile mode for each selected road.")
    run_id = uuid4().hex
    with TemporaryDirectory(dir=output, prefix=".working-") as scratch:
        work = Path(scratch)
        dem, roads, houses = (work / name for name in ("dem.tif", "roads.geojson", "houses.geojson"))
        empty_layer = '{"type":"FeatureCollection","features":[]}'
        write_vector(roads, payload.get("roads") or empty_layer, "roads")
        write_vector(houses, payload.get("houses") or empty_layer, "housing")
        area_paths, area_plans = {}, {}
        for cell in AREA_TYPES:
            name = cell.name.lower()
            if payload.get(name):
                area_paths[cell] = work / f"{name}.geojson"
                write_vector(area_paths[cell], payload[name], name)
                area_plans[cell] = LocalPlan.parse(payload.get(f"{name}Plan"))
        terrain_payload = payload.get("terrain")
        write_dem(dem, terrain_payload, resolve)
        raw_json = terrain_payload.get("json")
        if "file" not in terrain_payload and isinstance(raw_json, str) and raw_json.strip():
            (work / "terrain-input.json").write_text(raw_json, encoding="utf-8")
        result = run_files(
            dem, roads, houses, work, config, vector_crs=vector_crs,
            map_label="Original elevation and layout for this run", editor_url=f"/?run={run_id}",
            road_plan=road_plan, house_plan=house_plan, road_profiles=profiles, max_cells=MAX_MODEL_CELLS,
            asset_dir=output / "assets", allow_houses_without_terrain=True,
            allow_roads_outside_terrain=True,
            area_paths=area_paths, area_plans=area_plans,
        )
        (work / "editor.json").write_text(json.dumps({
            "vectorCrs": vector_crs,
            "config": asdict(config),
            "roadPlan": asdict(road_plan) if road_plan else None,
            "housePlan": asdict(house_plan) if house_plan else None,
            "roadProfiles": profiles,
            "terrainName": str(terrain_payload.get("name") or "Saved terrain")[:255],
            **{f"{cell.name.lower()}Plan": asdict(plan) for cell, plan in area_plans.items() if plan is not None},
        }), encoding="utf-8")
        work.rename(output / run_id)
    return _summary(run_id, result.report)


def _editable_inputs(
    roads: Path, houses: Path, reference: dict, metadata: dict | None = None,
) -> dict:
    saved = metadata or {}
    original = roads.parent / "terrain-input.json" if metadata is not None else None
    name = saved.get("terrainName") or ("Saved terrain" if metadata is not None else "Example terrain")
    return {
        "terrain": (
            original.read_text(encoding="utf-8") if original and original.is_file()
            else {"file": reference, "name": name}
        ),
        "roads": roads.read_text(encoding="utf-8-sig"),
        "houses": houses.read_text(encoding="utf-8-sig"),
        "vectorCrs": saved.get("vectorCrs") or "",
        "config": saved.get("config", asdict(Config())),
        "roadPlan": saved.get("roadPlan"),
        "housePlan": saved.get("housePlan"),
        "roadProfiles": saved.get("roadProfiles", {}),
        **{
            key: path.read_text(encoding="utf-8-sig")
            for key in ("water", "blocking")
            if metadata is not None and (path := roads.with_name(f"{key}.geojson")).is_file()
        },
        "waterPlan": saved.get("waterPlan"),
        "blockingPlan": saved.get("blockingPlan"),
    }


def oakville_drawing(inputs: dict) -> dict:
    """Express the Oakville layers in drawing units, with their alignment prefilled."""
    plan = LocalPlan(10, 603700, 4806100)
    for layer in ("roads", "houses"):
        document = json.loads(inputs[layer])
        document.pop("crs")
        for feature in document["features"]:
            geometry = translate(shape(feature["geometry"]), -plan.easting, -plan.northing)
            feature["geometry"] = mapping(scale(
                geometry, 1 / plan.metres_per_unit, 1 / plan.metres_per_unit, origin=(0, 0)
            ))
            if layer == "roads":
                feature["properties"]["width"] /= plan.metres_per_unit
        inputs[layer] = json.dumps(document, ensure_ascii=False)
    return {**inputs, "roadPlan": asdict(plan), "housePlan": asdict(plan)}


class EditorServer(ThreadingHTTPServer):
    def __init__(self, port: int, output: Path, example_root: Path) -> None:
        self.uploads = TemporaryDirectory(dir=output, prefix=".terrain-", ignore_cleanup_errors=True)
        super().__init__(("127.0.0.1", port), EditorHandler)
        self.output = output
        self.example_root = example_root
        self.hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        self.run_lock = Lock()

    def server_close(self) -> None:
        super().server_close()
        self.uploads.cleanup()

    def terrain_path(self, token: str) -> Path:
        return Path(self.uploads.name) / f"{token}.tif"

    def resolve_terrain(self, reference: object) -> Path:
        if not isinstance(reference, dict) or len(reference) != 1:
            raise ValueError("Select an elevation GeoTIFF.")
        kind, token = next(iter(reference.items()))
        if isinstance(token, str):
            if kind == "example" and token in EXAMPLE_TERRAIN:
                path = self.example_root / token / "dem.tif"
            elif kind == "run" and RUN_ID.fullmatch(token):
                path = self.output / token / "dem.tif"
            elif kind == "upload" and RUN_ID.fullmatch(token):
                path = self.terrain_path(token)
            else:
                raise ValueError("Select an elevation GeoTIFF.")
            if path.is_file():
                return path
        raise ValueError("This terrain is unavailable. Import it again or reopen its saved run.")


class EditorHandler(BaseHTTPRequestHandler):
    server: EditorServer

    def setup(self) -> None:
        self.request.settimeout(30)
        super().setup()

    def _headers(self, status: int, media_type: str, size: int, cache: str = "no-store") -> None:
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()

    def _send(self, status: int, media_type: str, content: bytes) -> None:
        self._headers(status, media_type, len(content))
        self.wfile.write(content)

    def _send_file(self, path: Path, media_type: str, cache: str = "no-store") -> None:
        with path.open("rb") as stream:
            try:
                self._headers(200, media_type, path.stat().st_size, cache)
                copyfileobj(stream, self.wfile, length=1024 * 1024)
            except (ConnectionError, TimeoutError):
                pass

    def _json(self, status: int, data: dict) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(data, allow_nan=False).encode("utf-8"))

    def _trusted_host(self) -> bool:
        if self.headers.get("Host") in self.server.hosts:
            return True
        self._json(403, {"error": "Open the editor at its local address."})
        return False

    def do_GET(self) -> None:
        if not self._trusted_host():
            return
        route = self.path.partition("?")[0]
        try:
            if route in ASSETS:
                name, media_type = ASSETS[route]
                asset = files("storming").joinpath("web", name)
                self._send(200, media_type, asset.read_bytes())
                return
            if route in EXAMPLES:
                data = self.server.example_root
                terrain_dir, vector_dir = EXAMPLES[route]
                inputs = _editable_inputs(
                    data / vector_dir / "roads.geojson", data / vector_dir / "houses.geojson",
                    {"example": terrain_dir},
                )
                if route == "/api/examples/oakville-drawing":
                    inputs = oakville_drawing(inputs)
                self._json(200, inputs)
                return
            if match := STORED_ROUTE.fullmatch(route):
                run_id = match[1]
                directory = self.server.output / run_id
                metadata = json.loads((directory / "editor.json").read_text(encoding="utf-8"))
                report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
                inputs = _editable_inputs(
                    directory / "roads.geojson", directory / "houses.geojson", {"run": run_id}, metadata,
                )
                self._json(200, {"inputs": inputs, "result": _summary(run_id, report)})
                return
            if match := RESULT_ROUTE.fullmatch(route):
                run_id, name = match.groups()
                if name in OUTPUT_TYPES:
                    self._send_file(self.server.output / run_id / name, OUTPUT_TYPES[name])
                    return
            if match := SHARED_ROUTE.fullmatch(route):
                name = match[1]
                path = self.server.output / "assets" / name
                if name in RESULT_ASSETS:
                    self._send_file(path, RESULT_ASSETS[name])
                    return
                if PLOTLY_ASSET.fullmatch(name):
                    self._send_file(path, "text/javascript; charset=utf-8", "public, max-age=31536000, immutable")
                    return
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RasterioError) as error:
            self._json(422, {"error": str(error)})
            return
        self._json(404, {"error": "The requested file or saved run was not found."})

    def do_POST(self) -> None:
        if not self._trusted_host():
            return
        upload = self.path == "/api/terrain-upload"
        if not upload and self.path not in {"/api/run", "/api/preview-terrain", "/api/preview-layer"}:
            self._json(404, {"error": "Unknown editor action."})
            return
        if self.headers.get("Origin") != f"http://{self.headers['Host']}":
            self._json(403, {"error": "Submit the inputs from the local editor page."})
            return
        types = {"image/tiff", "application/octet-stream"} if upload else {"application/json"}
        if self.headers.get_content_type() not in types:
            self._json(415, {"error": "Choose an elevation GeoTIFF." if upload else "The editor expects JSON inputs."})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._json(411, {"error": "The request needs a content length."})
            return
        if not 0 < length <= (MAX_UPLOAD_BYTES if upload else MAX_REQUEST_BYTES):
            limit = "1 GiB" if upload else "24 MiB"
            self._json(413, {"error": f"The selected input is empty or larger than {limit}."})
            return
        try:
            if upload:
                result = self._upload_terrain(length)
            else:
                payload = json.loads(self.rfile.read(length))
                if self.path == "/api/run":
                    with self.server.run_lock:
                        result = run_scenario(self.server.output, payload, self.server.resolve_terrain)
                elif self.path == "/api/preview-terrain":
                    result = self._preview_terrain(payload)
                else:
                    result = layer_preview(payload)
        except ConnectionError:
            return
        except TimeoutError:
            self._json(408, {"error": "The input upload timed out."})
            return
        except (ValueError, RecursionError, OverflowError, RasterioError, ShapelyError, OptimizationError) as error:
            self._json(422, {"error": str(error)})
            return
        except OSError:
            self._json(500, {"error": "Could not save the terrain or run. Check the available disk space."})
            return
        self._json(201 if upload or self.path == "/api/run" else 200, result)

    def _upload_terrain(self, remaining: int) -> dict:
        token = uuid4().hex
        path = self.server.terrain_path(token)
        try:
            with path.open("xb") as output:
                while remaining:
                    chunk = self.rfile.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ValueError("The terrain upload ended early. Select the file again.")
                    output.write(chunk)
                    remaining -= len(chunk)
            preview = preview_terrain(path)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return {"file": {"upload": token}, "preview": preview}

    def _preview_terrain(self, payload: object) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Expected terrain inputs.")
        dimensions = payload.get("dimensions")
        resolve = self.server.resolve_terrain
        if dimensions is None:
            with terrain_input(payload.get("terrain"), resolve) as path:
                return preview_terrain(path)
        if not isinstance(dimensions, dict) or dimensions.get("mode") not in ("flat", "resize"):
            raise ValueError("Choose whether to resize the current terrain or create a flat site.")
        token = uuid4().hex
        resized = self.server.terrain_path(token)
        source = nullcontext() if dimensions["mode"] == "flat" else terrain_input(payload.get("terrain"), resolve)
        try:
            with source as path:
                resize_terrain(resized, dimensions, path)
            preview = preview_terrain(resized)
        except BaseException:
            resized.unlink(missing_ok=True)
            raise
        return {"file": {"upload": token}, "preview": preview}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Edit terrain and map inputs in a local browser.")
    parser.add_argument("--port", type=int, default=8766, help="loopback port, default 8766")
    parser.add_argument("--out", type=Path, default=Path("out/editor"), help="folder for saved runs")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        with EditorServer(args.port, args.out.resolve(), Path("data").resolve()) as server:
            print(f"Terrain editor is ready at http://127.0.0.1:{server.server_port}/", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except OSError as error:
        parser.exit(1, f"Could not start the local editor. {error}\n")


if __name__ == "__main__":
    main()
