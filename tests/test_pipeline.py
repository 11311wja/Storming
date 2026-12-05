from contextlib import closing, redirect_stderr, redirect_stdout
from dataclasses import replace
from filecmp import cmp
from http.client import HTTPConnection
from io import StringIO
import json
from pathlib import Path
import re
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit
from urllib.request import url2pathname

from affine import Affine
import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_origin
from rasterio.warp import transform as warp_coordinates
from shapely import intersects_xy, union_all
from shapely.geometry import LineString, Point, box, mapping
from shapely.geometry.base import BaseGeometry

from storming.config import Config
from storming.editor import EditorServer, oakville_drawing, preview_scenario, run_scenario
from storming.editor_inputs import encode_terrain, terrain_as_json
from storming.editor_preview import layer_preview, preview_terrain, resize_terrain
from storming.export import load_map, save_map
from storming.file_pipeline import run_files
from storming.housing import House, load_houses
from storming.main import main
from storming.ontario import OntarioSite, SOURCES, download_terrain, find_places
from storming.pipeline import generate
from storming.rasterization import CellType
from storming.road_geometry import Road, find_junctions, load_roads
from storming.road_optimization import surface_elevation
from storming.road_surface import Surface
from storming.spatial import LocalPlan
from storming.terrain import Grid, Terrain


DATA = Path(__file__).resolve().parents[1] / "data"
CRS_METRES = CRS.from_epsg(32613)


def flat_terrain() -> Terrain:
    grid = Grid((60, 60), from_origin(0, 60, 1, 1), CRS_METRES)
    return Terrain(grid, np.full(grid.shape, 100.0), np.ones(grid.shape, dtype=bool))


def corridor(name: str, vertices: list[tuple[float, float]], width: float = 8.0) -> Road:
    line = LineString(vertices)
    return Road(name, line, line.buffer(width / 2, cap_style="flat"), width)


def write_geojson(path: Path, features: list[tuple[str, BaseGeometry, dict]], crs: str) -> None:
    path.write_text(json.dumps({
        "type": "FeatureCollection",
        "crs": {"type": "name", "properties": {"name": crs}},
        "features": [
            {"type": "Feature", "id": name, "geometry": mapping(geometry), "properties": properties}
            for name, geometry, properties in features
        ],
    }), encoding="utf-8")


class DemonstrationTests(unittest.TestCase):
    def test_location_coordinates_produce_a_bounded_metric_export(self) -> None:
        [place] = find_places("43.4029, -79.6429")
        site = OntarioSite.from_request({**place, "width": 600, "height": 400, "cell": 2})
        self.assertEqual(site.crs, 26917)
        params = site.export_parameters(SOURCES[0])
        self.assertEqual(params["size"], "300,200")
        west, south, east, north = map(float, params["bbox"].split(","))
        self.assertAlmostEqual(east - west, 600)
        self.assertAlmostEqual(north - south, 400)

    def test_ontario_terrain_falls_back_when_lidar_returns_untagged_nodata(self) -> None:
        [place] = find_places("55.985, -87.632")
        site = OntarioSite.from_request({**place, "width": 60, "height": 60})

        def tile(url: str, params: dict, limit: int) -> bytes:
            width, height = map(int, params["size"].split(","))
            left, bottom, right, top = map(float, params["bbox"].split(","))
            lidar = SOURCES[0].service in url
            values = np.full((height, width), np.finfo("float32").max if lidar else 102, dtype="float32")
            if not lidar:
                values[0, 0] = np.finfo("float32").max
            with rasterio.MemoryFile() as memory:
                with memory.open(
                    driver="GTiff", width=width, height=height, count=1, dtype="float32", crs=f"EPSG:{site.crs}",
                    transform=from_origin(left, top, (right - left) / width, (top - bottom) / height),
                ) as dataset:
                    dataset.write(values, 1)
                return memory.read()

        with tempfile.TemporaryDirectory() as scratch, patch("storming.ontario._fetch", side_effect=tile):
            dem = Path(scratch) / "terrain.tif"
            source = download_terrain(site, dem)
            self.assertEqual(source["name"], SOURCES[1].name)
            self.assertEqual(source["coverage"], 0.75)
            terrain = Terrain.load(dem)
            self.assertFalse(terrain.valid[0, 0])
            self.assertTrue(np.isnan(terrain.elevation[0, 0]))
            np.testing.assert_array_equal(terrain.elevation[terrain.valid], 102)

    def test_live_fit_returns_the_original_and_fitted_views_without_saving_a_run(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            roads = Path(scratch) / "roads.geojson"
            write_geojson(roads, [("Sketch", LineString([(7, 25), (29, 25), (51, 38)]), {"width": 8})], "EPSG:32613")
            terrain = flat_terrain()
            result = preview_scenario({
                "terrain": {"json": encode_terrain(terrain)}, "roads": roads.read_text(encoding="utf-8"),
            }, lambda _: self.fail("Pasted terrain should require no file lookup."))
            self.assertGreater(result["summary"]["roadCells"], 0)
            self.assertIsNone(result["summary"]["id"])
            self.assertGreater(result["metrics"]["maxCut"], 0)
            self.assertTrue(result["overlay"]["indices"])
            names = [trace["name"] for trace in result["figure"]["data"]]
            self.assertIn("Sketch · terrain", names)
            self.assertIn("Sketch · optimized", names)
            self.assertEqual(list(Path(scratch).iterdir()), [roads])

    def test_workspace_creates_exact_custom_extent_and_resizes_about_its_centre(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flat_path, resized_path = (Path(tmp) / name for name in ("flat.tif", "resized.tif"))
            resize_terrain(flat_path, {
                "mode": "flat", "width": 100, "height": 61, "cell": 3,
                "elevation": 97, "centre": [603970, 4806369], "crs": "EPSG:26917",
            })
            flat = preview_terrain(flat_path)
            resize_terrain(resized_path, {"mode": "resize", "width": 120, "height": 55, "cell": 2}, flat_path)
            resized = preview_terrain(resized_path)
        self.assertEqual((flat["cols"], flat["rows"]), (34, 21))
        self.assertEqual(flat["bounds"], (603920, 4806338.5, 604020, 4806399.5))
        self.assertEqual(flat["elevationRange"], [97, 97])
        self.assertEqual(resized["centre"], flat["centre"])
        self.assertEqual(resized["bounds"], (603910, 4806341.5, 604030, 4806396.5))
        values = np.asarray(resized["elevations"], dtype=float).reshape(28, 60)
        self.assertTrue(np.isnan(values[:, 0]).all())
        np.testing.assert_allclose(values[:, 10:-10], 97)

    def test_workspace_preview_applies_the_solver_drawing_alignment(self) -> None:
        aligned = layer_preview({
            "layer": "roads", "crs": "EPSG:26917",
            "plan": {"metres_per_unit": 10, "easting": 603700, "northing": 4806100},
            "source": json.dumps({
                "type": "FeatureCollection",
                "features": [{
                    "type": "Feature", "id": "Drawn road", "properties": {"width": 0.7},
                    "geometry": {"type": "LineString", "coordinates": [[0, 0], [2, 1]]},
                }],
            }),
        })
        self.assertEqual(aligned["crs"]["properties"]["name"], "EPSG:26917")
        self.assertEqual(aligned["features"][0]["geometry"]["coordinates"], ((603700, 4806100), (603720, 4806110)))
        self.assertEqual(aligned["features"][0]["properties"]["width"], 7)

    def test_oakville_drawing_units_match_and_selected_road_is_straight(self) -> None:
        data = DATA / "oakville"
        roads, houses = (data / name for name in ("roads.geojson", "houses.geojson"))
        drawing = oakville_drawing({"roads": roads.read_text(), "houses": houses.read_text()})
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            road_drawing, house_drawing = (parent / name for name in ("roads.geojson", "houses.geojson"))
            road_drawing.write_text(drawing["roads"], encoding="utf-8")
            house_drawing.write_text(drawing["houses"], encoding="utf-8")
            base = run_files(data / "dem.tif", roads, houses, parent / "metric", Config(), view_3d=False)
            aligned = run_files(
                data / "dem.tif", road_drawing, house_drawing, parent / "aligned", Config(),
                view_3d=False, road_plan=LocalPlan.parse(drawing["roadPlan"]),
                house_plan=LocalPlan.parse(drawing["housePlan"]), road_profiles={"Millward Avenue": "straight"},
            )
        np.testing.assert_array_equal(base.raster.classification, aligned.raster.classification)
        self.assertEqual(aligned.report["alignment"]["cell_size_m"], [1.0, 1.0])
        self.assertEqual(len(aligned.report["houses"]), 304)
        millward = next(road for road in aligned.report["roads"] if road["id"] == "Millward Avenue")
        self.assertEqual(millward["profile_mode"], "straight")
        self.assertLess(millward["max_abs_curvature"], 1e-7)

    def test_editor_reruns_an_edited_road_and_keeps_both_runs(self) -> None:
        sample = DATA / "neighborhood"
        road_text = (sample / "roads.geojson").read_text(encoding="utf-8")
        draft = {
            "terrain": {"json": terrain_as_json(DATA / "real" / "dem.tif")},
            "roads": road_text,
            "houses": (sample / "houses.geojson").read_text(encoding="utf-8"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            first = run_scenario(output, draft)
            edit = json.loads(road_text)
            edit["features"][0]["properties"]["width"] = 6
            second = run_scenario(output, {**draft, "roads": json.dumps(edit)})
            self.assertNotEqual(first["id"], second["id"])
            self.assertLess(second["roadCells"], first["roadCells"])
            self.assertEqual((output / first["id"] / "roads.geojson").read_text(encoding="utf-8"), road_text)
            saved = json.loads((output / second["id"] / "roads.geojson").read_text(encoding="utf-8"))
            self.assertEqual(saved["features"][0]["properties"]["width"], 6)
            for name in ("terrain.npz", "report.json", "explorer.html", "validation.html"):
                self.assertTrue((output / second["id"] / name).is_file())
            with self.assertRaisesRegex(ValueError, "Terrain JSON"):
                run_scenario(output, {**draft, "terrain": {"json": "not JSON"}})
            self.assertEqual({path.name for path in output.iterdir()}, {first["id"], second["id"], "assets"})

    def test_drawn_road_runs_with_housing_outside_extent_or_over_nodata(self) -> None:
        terrain = flat_terrain()
        terrain.valid[53:58, 2:7] = False
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            roads, houses = (output / name for name in ("roads.geojson", "houses.geojson"))
            write_geojson(roads, [("Drawn road", LineString([(10, 30), (45, 30)]), {"width": 6})], "EPSG:32613")
            write_geojson(houses, [
                ("Building 8751", box(100, 100, 105, 105), {}),
                ("House over a data gap", box(2, 2, 7, 7), {}),
                ("House inside the site", box(30, 40, 35, 44), {}),
            ], "EPSG:32613")
            original_housing = houses.read_text(encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Building 8751"):
                load_houses(houses, terrain)
            result = run_scenario(output, {
                "terrain": {"json": encode_terrain(terrain)},
                "roads": roads.read_text(encoding="utf-8"),
                "houses": original_housing,
            })
            run = output / result["id"]
            report = json.loads((run / "report.json").read_text(encoding="utf-8"))
            self.assertGreater(result["roadCells"], 0)
            self.assertEqual(result["houses"], 1)
            self.assertEqual(result["skippedHouses"], 2)
            self.assertEqual(report["housing_without_terrain"], ["Building 8751", "House over a data gap"])
            self.assertEqual([house["id"] for house in report["houses"]], ["House inside the site"])
            self.assertEqual((run / "houses.geojson").read_text(encoding="utf-8"), original_housing)
            map_data = (run / "explorer-data.js").read_text(encoding="utf-8")
            self.assertIn("House inside the site", map_data)
            self.assertNotIn("Building 8751", map_data)

    def test_editor_uses_roads_on_the_current_tile_and_keeps_off_site_drawings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            roads = output / "roads.geojson"
            off_site = ("Drawn road 1", LineString([(300, 15), (350, 15)]), {"width": 6})
            on_site = ("Drawn road 2", LineString([(10, 30), (45, 30)]), {"width": 6})
            write_geojson(roads, [off_site, on_site], "EPSG:32613")
            original = roads.read_text(encoding="utf-8")
            payload = {"terrain": {"json": encode_terrain(flat_terrain())}, "roads": original}

            result = run_scenario(output, payload)
            run = output / result["id"]
            report = json.loads((run / "report.json").read_text(encoding="utf-8"))
            self.assertGreater(result["roadCells"], 0)
            self.assertEqual(result["skippedRoads"], 1)
            self.assertEqual(report["roads_outside_terrain"], ["Drawn road 1"])
            self.assertEqual([road["id"] for road in report["roads"]], ["Drawn road 2"])
            self.assertEqual((run / "roads.geojson").read_text(encoding="utf-8"), original)

            write_geojson(roads, [off_site], "EPSG:32613")
            with self.assertRaisesRegex(ValueError, "All roads are outside this terrain"):
                run_scenario(output, {**payload, "roads": roads.read_text(encoding="utf-8")})

            partial = ("Partly covered road", LineString([(-10, 50), (25, 50)]), {"width": 6})
            write_geojson(roads, [partial], "EPSG:32613")
            with self.assertRaisesRegex(ValueError, "Partly covered road' has no terrain elevation at its starting point"):
                run_scenario(output, {**payload, "roads": roads.read_text(encoding="utf-8")})

    def test_editor_classifies_water_and_blocking_alongside_drawn_roads(self) -> None:
        def layer(identifier: str, geometry: BaseGeometry, properties: dict | None = None) -> str:
            return json.dumps({
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": CRS_METRES.to_string()}},
                "features": [{"type": "Feature", "id": identifier, "properties": properties or {}, "geometry": mapping(geometry)}],
            })

        terrain = flat_terrain()
        terrain.valid[10, 20] = False
        payload = {
            "terrain": {"json": encode_terrain(terrain)},
            "roads": layer("Drawn road", LineString([(5, 12), (55, 12)]), {"width": 6}),
            "water": layer("Pond", box(6, 28, 26, 52)),
            "blocking": layer("Barrier", box(18, 37, 36, 54)),
        }
        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch)
            result = run_scenario(output, payload)
            run = output / result["id"]
            modified, classes, labels = load_map(run / "terrain.npz")
            self.assertEqual(labels, {0: None, 1: "road", 2: "water", 3: "blocking"})
            self.assertEqual(classes[48, 30], CellType.ROAD)
            self.assertEqual(classes[22, 10], CellType.WATER)
            self.assertEqual(classes[17, 20], CellType.BLOCKING)
            self.assertEqual(classes[10, 20], CellType.UNCLASSIFIED)
            self.assertEqual(classes[0, 59], CellType.UNCLASSIFIED)
            np.testing.assert_array_equal(
                modified.elevation[np.isin(classes, (CellType.WATER, CellType.BLOCKING))], 100,
            )
            self.assertGreater(result["waterCells"], 0)
            self.assertGreater(result["blockingCells"], 0)
            self.assertIn('data-layer="water"', (run / "explorer.html").read_text(encoding="utf-8"))
            view = (run / "validation-data.js").read_text(encoding="utf-8")
            self.assertIn('"name":"Water"', view)
            self.assertIn('"name":"Blocking"', view)
            zones_only = run_scenario(output, {**payload, "roads": ""})
            self.assertEqual(zones_only["roadCells"], 0)
            self.assertEqual(zones_only["waterCells"], result["waterCells"])
            with self.assertRaisesRegex(ValueError, "overlaps water area 'Pond'"):
                run_scenario(output, {
                    **payload, "roads": layer("Crossing road", LineString([(5, 32), (55, 32)]), {"width": 6}),
                })

    def test_large_geotiff_upload_is_previewed_and_reused_at_full_resolution(self) -> None:
        width, height = 2050, 2100
        transform = from_origin(500000, 4800000, 1, 1)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            source = output / "large-terrain.tiff"
            with rasterio.open(
                source, "w", driver="GTiff", width=width, height=height, count=1, dtype="float32",
                crs=CRS_METRES, transform=transform,
            ) as dataset:
                elevations = np.full((height, width), 100, dtype=np.float32)
                elevations[1400, 1200] = 122.5
                dataset.write(elevations, 1)
            self.assertGreater(source.stat().st_size, 16 * 1024**2)
            roads, houses = (output / name for name in ("roads.geojson", "houses.geojson"))
            write_geojson(
                roads, [("Test road", LineString([(500020, 4799900), (500120, 4799900)]), {"width": 6})],
                "EPSG:32613",
            )
            write_geojson(houses, [], "EPSG:32613")
            with EditorServer(0, output, DATA) as server:
                worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
                worker.start()
                origin = f"http://127.0.0.1:{server.server_port}"
                try:
                    with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=30)) as client:
                        def post(route: str, payload: dict, status: int) -> dict:
                            client.request("POST", route, json.dumps(payload), {
                                "Origin": origin, "Content-Type": "application/json",
                            })
                            response = client.getresponse()
                            result = json.load(response)
                            self.assertEqual(response.status, status, result)
                            return result

                        with source.open("rb") as upload:
                            client.request("POST", "/api/terrain-upload", upload, {
                                "Origin": origin, "Content-Type": "image/tiff",
                                "Content-Length": str(source.stat().st_size),
                            })
                            response = client.getresponse()
                            imported = json.load(response)
                            self.assertEqual(response.status, 201, imported)
                        preview = imported["preview"]
                        self.assertEqual((preview["gridCols"], preview["gridRows"]), (width, height))
                        self.assertLessEqual(max(preview["cols"], preview["rows"]), 400)
                        self.assertEqual(len(preview["elevations"]), preview["cols"] * preview["rows"])
                        self.assertEqual(preview["bounds"], [500000, 4800000 - height, 500000 + width, 4800000])

                        inputs = {
                            "terrain": {"file": imported["file"], "name": source.name},
                            "roads": roads.read_text(encoding="utf-8"),
                            "houses": houses.read_text(encoding="utf-8"),
                        }
                        first = post("/api/run", inputs, 201)
                        for page, script in (("explorer", "explorer-data.js"), ("validation", "validation-data.js")):
                            client.request("GET", f"/runs/{first['id']}/{page}.html")
                            response = client.getresponse()
                            html = response.read().decode("utf-8")
                            self.assertEqual(response.status, 200)
                            self.assertIn(f'src="{script}"', html)
                            self.assertLess(len(html), 12_000)
                        client.request("GET", f"/api/runs/{first['id']}")
                        response = client.getresponse()
                        saved = json.load(response)
                        self.assertEqual(response.status, 200, saved)
                        self.assertEqual(saved["inputs"]["terrain"], {"file": {"run": first["id"]}, "name": source.name})
                        second = post("/api/run", saved["inputs"], 201)
                        self.assertEqual(first["roadCells"], second["roadCells"])
                        self.assertGreater(second["roadCells"], 0)
                finally:
                    server.shutdown()
                    worker.join()
            for result in (first, second):
                run = output / result["id"]
                self.assertTrue(cmp(source, run / "dem.tif", shallow=False))
                terrain, classification, _ = load_map(run / "terrain.npz")
                self.assertEqual(terrain.elevation.shape, (height, width))
                self.assertEqual(terrain.grid.transform, transform)
                self.assertEqual(terrain.elevation[1400, 1200], 122.5)
                self.assertEqual(classification[1400, 1200], CellType.UNCLASSIFIED)

    def test_neighborhood_explorer_links_inputs_and_loads_separate_map_data(self) -> None:
        dem = DATA / "real" / "dem.tif"
        roads = DATA / "neighborhood" / "roads.geojson"
        houses = DATA / "neighborhood" / "houses.geojson"
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            out = Path(tmp)
            self.assertEqual(main([
                "--dem", str(dem), "--roads", str(roads), "--houses", str(houses),
                "--out", tmp, "--explorer", "--no-view", "--map-label", "Test <site>",
            ]), 0)
            page = out / "explorer.html"
            html = page.read_text(encoding="utf-8")
            downloads = re.findall(r'<a\b(?=[^>]*\bdownload(?:=|\s|>))[^>]*\bhref="([^"]+)"', html)
            paths = {Path(url2pathname(urlsplit(urljoin(page.as_uri(), link)).path)).resolve() for link in downloads}
            self.assertEqual(paths, {dem, roads, houses})
            data = (out / "explorer-data.js").read_text(encoding="utf-8")
            self.assertTrue(data.startswith("window.stormingExplorerData = "))
            payload = json.loads(data.split("=", 1)[1].strip().removesuffix(";"))
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertLess(len(html), 12_000)
        self.assertIn('src="explorer-data.js"', html)
        self.assertNotIn("base64", html)
        terrain = Terrain.load(dem)
        elevation = np.asarray(payload["elevations"], dtype=float).reshape(payload["rows"], payload["cols"])
        np.testing.assert_allclose(elevation, terrain.elevation, rtol=0, atol=0.00500001)
        self.assertEqual(payload["transform"], list(terrain.grid.transform[:6]))
        self.assertEqual(payload["crs"], terrain.grid.crs.to_string())
        self.assertEqual([road["id"] for road in payload["roads"]], [road["id"] for road in report["roads"]])
        self.assertEqual([house["id"] for house in payload["houses"]], [house["id"] for house in report["houses"]])
        self.assertEqual(len(report["roads"]), 3)
        self.assertEqual(len(report["junctions"]), 2)
        self.assertEqual(len(report["houses"]), 8)
        for junction in report["junctions"]:
            self.assertLess(junction["elevation_mismatch"], 1e-7)
        for house in report["houses"]:
            self.assertLessEqual(abs(house["driveway"]["grade_to_house"]), Config().max_driveway_grade + 1e-7)
        self.assertIn("Test &lt;site&gt;", html)
        self.assertNotIn('href="validation.html"', html)

    def test_both_datasets_round_trip_through_the_cli(self) -> None:
        for name in ("synthetic", "real"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                data = DATA / name
                out = Path(tmp)
                args = [
                    "--dem", str(data / "dem.tif"), "--roads", str(data / "roads.geojson"),
                    "--houses", str(data / "houses.geojson"), "--out", str(out), "--no-view",
                ]
                before = [(data / path).read_bytes() for path in ("dem.tif", "roads.geojson", "houses.geojson")]
                with redirect_stdout(StringIO()):
                    self.assertEqual(main(args), 0)
                after = [(data / path).read_bytes() for path in ("dem.tif", "roads.geojson", "houses.geojson")]
                self.assertEqual(after, before)
                original = Terrain.load(data / "dem.tif")
                modified, classes, labels = load_map(out / "terrain.npz")
                self.assertEqual(modified.grid, original.grid)
                np.testing.assert_array_equal(modified.valid, original.valid)
                self.assertEqual(labels, {0: None, 1: "road", 2: "water", 3: "blocking"})
                self.assertEqual(classes.shape, original.grid.shape)

                config = Config()
                roads = load_roads(data / "roads.geojson", original.grid.crs, config.station_spacing)
                houses = load_houses(data / "houses.geojson", original)
                y, x = np.indices(original.grid.shape)
                east, north = original.grid.xy(y, x)
                expected_road = original.valid & intersects_xy(union_all([r.footprint for r in roads]), east, north)
                expected_road &= ~intersects_xy(union_all([h.footprint for h in houses]), east, north)
                np.testing.assert_array_equal(classes == CellType.ROAD, expected_road)
                self.assertGreater(expected_road.sum(), 0)
                np.testing.assert_array_equal(modified.elevation[~expected_road], original.elevation[~expected_road])
                self.assertGreater(np.max(np.abs(modified.elevation - original.elevation)), 0.1)

                vectors = json.loads((data / "roads.geojson").read_text(encoding="utf-8"))
                line = vectors["features"][0]["geometry"]["coordinates"]
                outline = vectors["features"][1]["geometry"]["coordinates"][0]
                np.testing.assert_array_equal(roads[0].line.coords, line)
                np.testing.assert_array_equal(roads[1].footprint.exterior.coords, outline)
                report = json.loads((out / "report.json").read_text(encoding="utf-8"))
                self.assertEqual(report["road_cells"], int(expected_road.sum()))
                self.assertEqual(len(report["junctions"]), 1)
                self.assertLess(report["junctions"][0]["elevation_mismatch"], 1e-7)
                for approach in report["junctions"][0]["approaches"]:
                    road = next(road for road in roads if road.id == approach["road"])
                    self.assertLess(road.line.distance(Point(approach["point"])), 1e-7)
                for road in report["roads"]:
                    self.assertLessEqual(road["max_abs_grade"], config.max_road_grade + 1e-7)
                    self.assertLessEqual(road["max_abs_curvature"], config.max_vertical_curvature + 1e-7)
                for house in report["houses"]:
                    driveway = house["driveway"]
                    self.assertLessEqual(abs(driveway["grade_to_house"]), config.max_driveway_grade + 1e-7)
                    self.assertAlmostEqual(driveway["rise_to_house"], house["elevation"] - driveway["road_elevation"])
                edges = report["road_edges"]
                self.assertGreater(edges["max_abs_jump"], config.edge_jump_threshold)
                self.assertGreater(len(edges["significant_jumps"]), 0)
                for edge in edges["significant_jumps"]:
                    self.assertGreater(abs(edge["road_minus_terrain"]), config.edge_jump_threshold)
                    self.assertAlmostEqual(edge["terrain_elevation"], float(original.sample(edge["x"], edge["y"])))


class EngineeringTests(unittest.TestCase):
    def test_profile_derivatives_are_continuous_at_nonuniform_stations(self) -> None:
        folder = DATA / "synthetic"
        terrain = Terrain.load(folder / "dem.tif")
        config = Config()
        roads = load_roads(folder / "roads.geojson", terrain.grid.crs, config.station_spacing)
        houses = load_houses(folder / "houses.geojson", terrain)
        result = generate(terrain, roads, houses, config)
        junction = find_junctions(roads)[0]
        for i, profile in enumerate(result.profiles):
            station = profile.station
            self.assertGreater(np.ptp(np.diff(station)), 0.01)
            self.assertIn(junction.stations[i], station)
            np.testing.assert_allclose(profile.evaluate(station), profile.elevation, atol=2e-7, rtol=0)
            inner = station[1:-1]
            before = (profile.evaluate(inner) - profile.evaluate(inner - 1e-3)) / 1e-3
            after = (profile.evaluate(inner + 1e-3) - profile.evaluate(inner)) / 1e-3
            for derivative in (before, after):
                np.testing.assert_allclose(derivative, profile.grade[1:-1], atol=2e-5, rtol=0)
                self.assertLessEqual(np.max(np.abs(derivative)), config.max_road_grade + 2e-5)

    def test_junction_surface_agrees_across_the_shared_footprint(self) -> None:
        terrain = flat_terrain()
        row, col = np.indices(terrain.grid.shape)
        terrain = replace(terrain, elevation=terrain.elevation + 0.045 * col - 0.025 * row)
        a = corridor("east", [(5, 30), (52, 30)])
        b = corridor("north", [(31, 8), (31, 55)])
        roads = [a, b]
        config = Config()
        junctions = find_junctions(roads)
        surface = Surface(roads, junctions, config)
        profiles = generate(terrain, roads, [], config).profiles
        values = np.linspace(0, 8, 17)
        x, y = np.meshgrid(27 + values, 26 + values)
        za = surface_elevation(surface, profiles, 0, x.ravel(), y.ravel())
        zb = surface_elevation(surface, profiles, 1, x.ravel(), y.ravel())
        np.testing.assert_allclose(za, zb, atol=1e-8, rtol=0)
        # Approach one shared edge from two sides and confirm convergence.
        edge = np.array([27.0 - 1e-5, 27.0 + 1e-5])
        z0 = surface_elevation(surface, profiles, 0, edge[:1], np.array([29.0]))
        z1 = surface_elevation(surface, profiles, 1, edge[1:], np.array([29.0]))
        self.assertLess(abs(z0.item() - z1.item()), 1e-5)

    def test_offset_t_junction_and_crown(self) -> None:
        roads = [
            corridor("through", [(5, 30), (55, 30)]),
            corridor("branch", [(30, 8), (30, 26)]),
        ]
        config = Config(cross_slope=0.03)
        junctions = find_junctions(roads)
        self.assertEqual(len(junctions), 1)
        self.assertEqual(junctions[0].stations, (25.0, 18.0))
        result = generate(flat_terrain(), roads, [], config)
        surface = Surface(roads, junctions, config)
        z = surface_elevation(
            surface, result.profiles, 0, np.array([10.0, 10.0, 10.0]), np.array([30.0, 28.0, 32.0]),
        )
        np.testing.assert_allclose(z, [100.0, 99.94, 99.94], rtol=0, atol=1e-7)

    def test_bend_does_not_jump_at_the_nearest_segment_bisector(self) -> None:
        road = corridor("bend", [(8, 20), (40, 20), (40, 52)])
        terrain = flat_terrain()
        rows, cols = np.indices(terrain.grid.shape)
        terrain = replace(terrain, elevation=terrain.elevation + 0.05 * (cols - rows))
        config = Config()
        profiles = generate(terrain, [road], [], config).profiles
        surface = Surface([road], [], config)
        z = surface_elevation(
            surface, profiles, 0, np.array([37.0 - 1e-5, 37.0 + 1e-5]), np.array([23.0, 23.0]),
        )
        self.assertLess(abs(z[0] - z[1]), 1e-5)

    def test_touching_house_has_priority_then_overlap_is_rejected(self) -> None:
        terrain = flat_terrain()
        road = corridor("street", [(5, 30.5), (55, 30.5)])
        home = House("home", box(12, 34.5, 20, 41), 100.0, "footprint_median")
        result = generate(terrain, [road], [home], Config())
        driveway = result.report["houses"][0]["driveway"]
        self.assertEqual(driveway["distance"], 0)
        self.assertIsNone(driveway["grade_to_house"])
        self.assertAlmostEqual(driveway["road_elevation"], 100.0)
        self.assertEqual(result.raster.classification[25, 14], CellType.UNCLASSIFIED)
        self.assertEqual(result.raster.classification[25, 8], CellType.ROAD)
        overlapping = replace(home, footprint=box(12, 33, 20, 41))
        with self.assertRaisesRegex(ValueError, "overlaps housing"):
            generate(terrain, [road], [overlapping], Config())

    def test_conflicting_driveways_fail_the_cli_without_creating_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            terrain = flat_terrain()
            row, _ = np.indices(terrain.grid.shape)
            dem = parent / "elevation.tif"
            with rasterio.open(
                dem, "w", driver="GTiff", dtype="float64", count=1, width=60, height=60,
                crs=terrain.grid.crs, transform=terrain.grid.transform,
            ) as dataset:
                dataset.write(100.0 + row * 0.5, 1)
            roads = parent / "roads.geojson"
            write_geojson(roads, [("street", LineString([(5, 30), (55, 30)]), {"width": 8})], "EPSG:32613")
            houses = parent / "houses.geojson"
            write_geojson(
                houses, [("north", box(18, 35, 25, 44), {}), ("south", box(18, 16, 25, 25), {})],
                "EPSG:32613",
            )
            config = parent / "config.json"
            config.write_text('{"max_road_grade": 0, "max_driveway_grade": 0}', encoding="utf-8")
            out = parent / "output"
            error = StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as status:
                main([
                    "--dem", str(dem), "--roads", str(roads), "--houses", str(houses),
                    "--out", str(out), "--config", str(config), "--no-view",
                ])
            self.assertEqual(status.exception.code, 2)
            self.assertRegex(error.getvalue(), "Infeasible road profiles")
            self.assertFalse(out.exists())

    def test_rotated_grid_and_nodata_survive_export(self) -> None:
        transform = Affine.translation(500000, 4400000) * Affine.rotation(15) * Affine.scale(2, -2)
        grid = Grid((30, 40), transform, CRS_METRES, "Point")
        elevation = np.full(grid.shape, 90.0)
        elevation[14, 18] = -9999
        terrain = Terrain(grid, elevation, elevation != -9999)
        line = [transform * coordinate for coordinate in [(5, 14), (35, 14)]]
        road = corridor("rotated", line)
        config = Config()
        result = generate(terrain, [road], [], config)
        self.assertEqual(result.raster.classification[14, 18], CellType.UNCLASSIFIED)
        self.assertEqual(result.raster.classification[14, 19], CellType.ROAD)
        self.assertEqual(result.raster.elevation[14, 18], -9999)
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "map.npz"
            save_map(archive, terrain, result.raster)
            restored, classes, _ = load_map(archive)
        self.assertEqual(restored.grid, grid)
        np.testing.assert_array_equal(restored.valid, terrain.valid)
        np.testing.assert_array_equal(classes, result.raster.classification)
        np.testing.assert_array_equal(restored.elevation, result.raster.elevation)

    def test_geographic_roads_reproject_to_the_metric_grid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "roads.geojson"
            x, y = [500000, 500080], [4400030, 4400090]
            lon, lat = warp_coordinates(CRS_METRES, CRS.from_epsg(4326), x, y)
            write_geojson(file, [("road", LineString(zip(lon, lat)), {"width": 8})], "EPSG:4326")
            result = load_roads(file, CRS_METRES, 5)
            np.testing.assert_allclose(result[0].line.coords, list(zip(x, y)), atol=1e-6, rtol=0)
            self.assertEqual(result[0].width, 8)
            write_geojson(file, [("road", LineString(zip(x, y)), {"width": 8})], "EPSG:4326")
            with self.assertRaisesRegex(ValueError, "coordinates fall outside"):
                load_roads(file, CRS_METRES, 5)

    def test_geographic_dem_and_foot_elevations_normalize_to_metres(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "geographic.tif"
            with rasterio.open(
                path, "w", driver="GTiff", width=8, height=8, count=1, dtype="float64",
                crs="EPSG:4326", transform=from_origin(-79.716, 43.403, 0.00002, 0.00002),
            ) as dem:
                dem.write(np.full((8, 8), 100.0), 1)
                dem.set_band_unit(1, "ft")
            terrain = Terrain.load(path)
        self.assertEqual(terrain.grid.crs.to_epsg(), 32617)
        self.assertEqual(terrain.source_grid.crs.to_epsg(), 4326)
        np.testing.assert_allclose(terrain.elevation[terrain.valid], 30.48)


if __name__ == "__main__":
    unittest.main()
