import base64
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import re
import tempfile
import unittest

from affine import Affine
import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_origin
from shapely import intersects_xy, union_all
from shapely.geometry import LineString, Point, box, mapping
from shapely.geometry.base import BaseGeometry

from storming.config import Config
from storming.export import load_map, save_map
from storming.housing import House, load_houses
from storming.main import main
from storming.pipeline import generate
from storming.rasterization import CellType
from storming.road_geometry import Road, find_junctions, load_roads
from storming.road_optimization import surface_elevation
from storming.road_surface import Surface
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
    def test_neighborhood_explorer_embeds_the_solver_inputs(self) -> None:
        dem = DATA / "real" / "dem.tif"
        roads = DATA / "neighborhood" / "roads.geojson"
        houses = DATA / "neighborhood" / "houses.geojson"
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            out = Path(tmp)
            self.assertEqual(main([
                "--dem", str(dem), "--roads", str(roads), "--houses", str(houses),
                "--out", tmp, "--explorer", "--no-view", "--map-label", "Test <site>",
            ]), 0)
            html = (out / "explorer.html").read_text(encoding="utf-8")
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        match = re.search(r'<script id="map-data" type="application/json">([^<]+)</script>', html)
        self.assertIsNotNone(match)
        payload = json.loads(match.group(1))
        for key, original_file in (("dem", dem), ("roads", roads), ("houses", houses)):
            download = payload["files"][key]
            self.assertEqual(download["name"], original_file.name)
            self.assertEqual(base64.b64decode(download["content"]), original_file.read_bytes())
        terrain = Terrain.load(dem)
        embedded = np.frombuffer(base64.b64decode(payload["elevationData"]), dtype="<f8")
        np.testing.assert_array_equal(embedded.reshape(payload["rows"], payload["cols"]), terrain.elevation)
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
                self.assertEqual(labels, {0: None, 1: "road"})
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

    def test_crs_mismatch_is_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "roads.geojson"
            write_geojson(file, [("road", LineString([(5, 30), (55, 30)]), {"width": 8})], "EPSG:4326")
            with self.assertRaisesRegex(ValueError, "does not match elevation CRS"):
                load_roads(file, CRS_METRES, 5)


if __name__ == "__main__":
    unittest.main()
