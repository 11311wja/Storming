"""Synthetic checks for D8 runoff and joint drainage network design."""

from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from affine import Affine
import numpy as np
import rasterio
from rasterio.crs import CRS
from rasterio.transform import from_bounds
from shapely.geometry import LineString, Point, Polygon, box, mapping, shape

from storming.drainage import design_drainage, export_design, pond_constraints, selected_region, validate
from storming.drainage_network import Node, PipeRoute, make_network
from storming.drainage_optimizer import DrainageConfig, optimize_network
from storming.editor import run_drainage
from storming.ontario import SOURCES
from storming.rasterization import CellType
from storming.surface_flow import analyze_flow
from storming.terrain import Grid, Terrain


def terrain(values):
    z = np.asarray(values, dtype=float)
    grid = Grid(z.shape, Affine.translation(600000, 4806000) * Affine.scale(1, -1), CRS.from_epsg(26917))
    return Terrain(grid, z, np.ones(z.shape, dtype=bool))


def surface(site, *, blocked=None):
    empty = np.zeros(site.grid.shape, dtype=bool)
    return analyze_flow(site, empty, empty if blocked is None else blocked, np.ones(site.grid.shape), 36)


def graded_road_model():
    rows, cols = np.indices((34, 62))
    site = terrain(101 - 0.025 * cols + 0.10 * abs(rows - 16))
    start, end = (600002, 4805983.5), (600060, 4805983.5)
    line = LineString([start, end])
    road = SimpleNamespace(line=line, width=6, footprint=line.buffer(3))
    classification = np.zeros(site.grid.shape, dtype=np.uint8)
    classification[14:19, 2:60] = CellType.ROAD
    raster = SimpleNamespace(elevation=site.elevation.copy(), classification=classification)
    return SimpleNamespace(terrain=site, result=SimpleNamespace(raster=raster, report={}), roads=[road], houses=[], areas={})


class SurfaceTests(unittest.TestCase):
    def test_slopes_flats_and_valleys_conserve_upstream_flow(self):
        rows, cols = np.indices((13, 18))
        for label, z in {
            "slope": -cols, "flat": rows * 0, "valley": 2 * abs(rows - 6) - cols,
            "hill": -((rows - 6) ** 2 + (cols - 8) ** 2),
        }.items():
            with self.subTest(label):
                flow = surface(terrain(z))
                self.assertAlmostEqual(flow.upstream[flow.receiver < 0].sum(), 13 * 18 * 1e-5)
                ranks = np.argsort(flow.order)
                routed = np.flatnonzero(flow.receiver >= 0)
                self.assertTrue(np.all(ranks[flow.receiver[routed]] < ranks[routed]))
                if label == "slope":
                    self.assertEqual(flow.direction[6 * 18 + 5], 3)
                if label == "valley":
                    self.assertGreater(flow.area[6 * 18 + 15], flow.area[2 * 18 + 15])

    def test_depression_storage_and_closed_partition(self):
        z = np.full((9, 9), 2.0)
        z[4, 4] = 0
        site = terrain(z)
        flow = surface(site)
        inside = np.ones(z.size, dtype=bool)
        constraints, ponds = pond_constraints(site, flow, inside, DrainageConfig(max_ponding=0.5))
        self.assertEqual(ponds[0]["spill_storage"], 2)
        self.assertEqual(ponds[0]["allowed_storage"], 0.5)
        self.assertAlmostEqual(constraints[0][1], 0.5 / (15 * 60))
        wall = np.zeros(z.shape, dtype=bool)
        wall[3:6, 3:6] = True
        wall[4, 4] = False
        isolated = surface(site, blocked=wall)
        ponds = pond_constraints(site, isolated, inside, DrainageConfig())[1]
        self.assertTrue(any(pool["closed"] for pool in ponds))
        self.assertEqual(site.elevation[4, 4], 0)


class NetworkTests(unittest.TestCase):
    def test_drainage_beyond_initial_map_uses_only_chosen_section(self):
        source = SOURCES[0]
        original_bounds = (600000, 4805950, 600060, 4806000)
        selected = (600085.2, 4805964.2, 600139.8, 4805993.8)
        destination = [600124, 4805973]

        def write_dem(path, bounds, width, height):
            affine = from_bounds(*bounds, width, height)
            grid = Grid((height, width), affine, CRS.from_epsg(26917))
            x, y = grid.xy(*np.indices(grid.shape))
            z = 101 - .02 * (x - 600000) + .07 * abs(y - 4805980.5)
            with rasterio.open(path, 'w', driver='GTiff', count=1, dtype='float64',
                               width=width, height=height, crs=grid.crs, transform=affine) as output:
                output.write(z, 1)

        def download(site, path, *, source_name):
            self.assertEqual(source_name, source.name)
            params = site.export_parameters(source)
            bounds = tuple(map(float, params["bbox"].split(",")))
            self.assertTrue(box(*bounds).covers(box(*selected)))
            self.assertLess(bounds[2], 600200)
            write_dem(path, bounds, *map(int, params["size"].split(",")))

        road_map = {
            "type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": "EPSG:26917"}},
            "features": [
                {"type": "Feature", "id": road_id, "properties": {"width": 7}, "geometry": {
                    "type": "LineString", "coordinates": [[start, 4805980.5], [end, 4805980.5]],
                }}
                for road_id, start, end in (("Crosses the study", 600036, 600126), ("Far road", 620600, 620650))
            ],
        }
        for identifier, footprint, properties in (
            ("Transit platform", box(600090, 4805987, 600095, 4805992), {"highway": "platform"}),
            ("Remote footprint", box(620600, 4805987, 620610, 4805992), {}),
        ):
            road_map["features"].append({"type": "Feature", "id": identifier, "properties": properties,
                                         "geometry": mapping(footprint)})
        request = {
            "terrain": {"file": {"example": "oakville"}, "location": {"source": {"name": source.name}}},
            "roads": json.dumps(road_map),
            "drainage": {"region": selected, "destination": destination, "config": {"solve_seconds": 8}},
        }
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            original = directory / "initial.tif"
            write_dem(original, original_bounds, 60, 50)
            with patch("storming.model_extent.download_terrain", side_effect=download) as fetch:
                result = run_drainage(directory, request, lambda _: original)
            self.assertEqual(fetch.call_count, 1)
            report = result["report"]
            self.assertEqual(report["status"], "feasible")
            self.assertEqual(report["skipped_import_features"], 1)
            self.assertEqual(report["region"], selected)
            for node in report["design"]["nodes"]:
                self.assertTrue(box(*selected).covers(Point(node["x"], node["y"])))
            for pipe in report["design"]["pipes"]:
                self.assertTrue(box(*selected).covers(LineString(pipe["coordinates"])))
            (archive,) = (directory / "drainage").glob("*.zip")
            with zipfile.ZipFile(archive) as data, np.load(BytesIO(data.read("surface-flow.npz"))) as cells:
                affine = Affine(*cells["transform"])
                height, width = cells["valid"].shape
                rows, cols = np.indices((height, width))
                x, y = affine * (cols + 0.5, rows + 0.5)
                outside = (x < selected[0]) | (x > selected[2]) | (y < selected[1]) | (y > selected[3])
                self.assertFalse(cells["valid"][outside].any())
                self.assertFalse(cells["natural_runoff_m3s"][outside].any())

    def test_destination_outside_selected_box_gets_specific_message(self):
        with self.assertRaisesRegex(ValueError, "Click inside the drainage box"):
            selected_region({"region": [0, 0, 15, 15], "destination": [2, 19]})

    def test_receiving_area_selects_usable_outlets_on_the_bank(self):
        model = graded_road_model()
        pond = box(600054, 4805973, 600061, 4805979)
        model.areas[CellType.WATER] = [SimpleNamespace(footprint=pond)]
        receiving = box(600050, 4805971, 600062, 4805981)
        request = {
            "region": model.terrain.grid.bounds, "destinationArea": receiving.bounds,
            "config": {"solve_seconds": 8, "allow_offroad": False},
        }
        with TemporaryDirectory() as tmp:
            report, _, _ = design_drainage(model, request, None, Path(tmp))
        self.assertEqual(report["status"], "feasible")
        result = report["destination"]
        self.assertTrue(report["config"]["allow_offroad"])
        self.assertTrue(result["at_bank"])
        self.assertGreater(result["candidates"], 1)
        outlets = [node for node in report["design"]["nodes"] if node["kind"] == "outlet"]
        self.assertTrue(outlets)
        self.assertEqual(len(outlets), len(result["outlets"]))
        self.assertIn(result["outlet"], [item["point"] for item in result["outlets"]])
        for outlet in outlets:
            chosen = Point(outlet["x"], outlet["y"])
            self.assertTrue(receiving.covers(chosen))
            self.assertFalse(pond.covers(chosen))
            self.assertLessEqual(pond.distance(chosen), 2)
            self.assertTrue(any(pipe["end"] == outlet["id"] for pipe in report["design"]["pipes"]))

    def test_concave_receiving_polygon_keeps_outlet_out_of_cutout(self):
        model = graded_road_model()
        receiving = Polygon([(600047, 4805967), (600061, 4805967), (600061, 4805971),
                             (600051, 4805971), (600051, 4805979), (600047, 4805979)])
        request = {"region": model.terrain.grid.bounds, "destinationArea": mapping(receiving),
                   "config": {"solve_seconds": 8}}
        request["destinationArea"]["coordinates"] = [
            list(ring) for ring in request["destinationArea"]["coordinates"]
        ]
        with TemporaryDirectory() as tmp:
            report, _, _ = design_drainage(model, request, None, Path(tmp))
        self.assertEqual(report["status"], "feasible")
        self.assertTrue(shape(report["destination"]["geometry"]).equals(receiving))
        self.assertTrue(receiving.covers(Point(report["destination"]["outlet"])))
        for pipe in report["design"]["pipes"]:
            self.assertGreater(pipe["start_invert"], pipe["end_invert"])
            self.assertAlmostEqual((pipe["start_invert"] - pipe["end_invert"]) / pipe["length"], pipe["slope"])

    def test_crossing_receiving_polygon_is_rejected(self):
        request = {"region": [0, 0, 20, 20], "destinationArea": {
            "type": "Polygon", "coordinates": [[[2, 2], [8, 8], [8, 2], [2, 8], [2, 2]]],
        }}
        with self.assertRaisesRegex(ValueError, "edges from crossing"):
            selected_region(request)

    def test_two_road_sections_can_share_a_receiving_area_via_two_outlets(self):
        site = terrain(np.tile(np.arange(20, 0, -1) * 0.03 + 100, (6, 1)))
        flow = surface(site)
        road_cells = np.array([1 * 20 + 8, 4 * 20 + 8])
        nodes = [
            Node(0, 25, 100, "inlet", road_cells[0], section=0),
            Node(0, 0, 100, "inlet", road_cells[1], section=1),
            Node(20, 25, 100, "outlet", invert=97.8, capacity=0.00009),
            Node(20, 0, 100, "outlet", invert=97.8, capacity=0.00009),
        ]
        routes = []
        for start, end in ((0, 2), (0, 3), (1, 2), (1, 3)):
            points = ((nodes[start].x, nodes[start].y), (nodes[end].x, nodes[end].y))
            routes.append(PipeRoute(start, end, points, LineString(points).length,
                                    np.array([0, 1]), np.array([100, 100]), 100, 0))
        config = DrainageConfig(solve_seconds=8)
        _, design, status = optimize_network(nodes, routes, [0, 1], road_cells, [], flow, config, capture_goal=0.16)
        self.assertEqual(status, "feasible")
        self.assertEqual(design["served_sections"], [0, 1])
        self.assertEqual({node["id"] for node in design["nodes"] if node["kind"] == "outlet"}, {2, 3})
        self.assertGreater(sum(design["captured"].values()), nodes[2].capacity)

    def test_routing_costs_change_which_alignment_is_selected(self):
        site = terrain(np.tile(np.arange(10, 0, -1) * 0.03 + 100, (5, 1)))
        flow = surface(site)
        cell = 22
        nodes = [Node(0, 0, 100, "inlet", cell), Node(10, 0, 100, "outlet", invert=97.5, capacity=1)]
        routes = []
        for coordinates, offroad in [(((0, 0), (5, 3), (10, 0)), 0), (((0, 0), (10, 0)), 10)]:
            length = LineString(coordinates).length
            routes.append(PipeRoute(0, 1, coordinates, length, np.array([0, .5, 1]),
                                    np.array([100, 100, 100]), 100, offroad))
        config = DrainageConfig(max_road_flow=0.005, solve_seconds=8, road_corridor_cost=5, offroad_cost=100)
        for options, expected in [(config, 0), (replace(config, road_corridor_cost=100, offroad_cost=5), 10)]:
            _, best, status = optimize_network(nodes, routes, [0], np.array([cell]), [], flow, options)
            self.assertEqual(status, "feasible")
            pipe, = best["pipes"]
            self.assertEqual(pipe["offroad_length"], expected)
            self.assertAlmostEqual(best["costs"]["offroad"], expected * options.offroad_cost)
            self.assertAlmostEqual(best["costs"]["road_corridor"], (pipe["length"] - expected) * options.road_corridor_cost)

    def test_joint_capture_builds_shared_gravity_trunk_and_improves_excavation(self):
        site = terrain(np.tile(np.arange(10, 0, -1) * 0.03 + 100, (5, 1)))
        flow = surface(site)
        first, second = 1 * 10 + 2, 3 * 10 + 2
        roads = np.array([first, second])
        nodes = [
            Node(0, 1, 100.5, "inlet", first), Node(0, -1, 100.5, "inlet", second),
            Node(18, 0, 101, "junction"), Node(35, 0, 100, "outlet", invert=97.5, capacity=1),
        ]
        routes = []
        for start, end in ((0, 2), (1, 2), (2, 3)):
            coords = tuple((nodes[i].x, nodes[i].y) for i in (start, end))
            route = LineString(coords)
            levels = np.array([nodes[start].ground, 101.2, nodes[end].ground])
            routes.append(PipeRoute(start, end, coords, route.length, np.array([0, 0.5, 1]), levels,
                                    float((levels[0] + 2 * levels[1] + levels[2]) / 4), 0))
        config = DrainageConfig(max_road_flow=0.005, solve_seconds=8)
        initial, best, status = optimize_network(nodes, routes, [0, 1], roads, [], flow, config)
        self.assertEqual(status, "feasible")
        self.assertIsNotNone(initial)
        self.assertGreaterEqual(initial["cost"], best["cost"])
        self.assertEqual(len(best["pipes"]), 3)
        validate(best, flow, roads, [], box(60, 60, 70, 70), config)
        trunk = next(pipe for pipe in best["pipes"] if pipe["end"] == 3)
        self.assertAlmostEqual(trunk["flow"], sum(best["captured"].values()))
        self.assertGreaterEqual(trunk["min_cover"], config.cover - 1e-6)
        low_capacity = [*nodes[:3], replace(nodes[3], capacity=1e-8)]
        self.assertEqual(optimize_network(low_capacity, routes, [0, 1], roads, [], flow, config)[2], "infeasible")

    def test_region_run_preserves_phase_one_and_exports_data(self):
        model = graded_road_model()
        site = model.terrain
        bounds = site.grid.bounds
        road, = model.roads
        raster = model.result.raster
        classification = raster.classification
        outlet = {"point": [600059, 4805984], "invert": 97.5, "capacity": 150}
        request = {"region": list(bounds), "outlets": [outlet], "config": {"solve_seconds": 8, "max_road_flow": 8}}
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            report, display, grids = design_drainage(model, request, None, directory)
            self.assertEqual(report["status"], "feasible")
            self.assertTrue(display["arrows"])
            np.testing.assert_array_equal(raster.elevation, grids[0].elevation)
            np.testing.assert_array_equal(classification, grids[1])
            target = directory / "storm-drainage.zip"
            export_design(target, *grids, report)
            with zipfile.ZipFile(target) as archive:
                self.assertEqual(set(archive.namelist()), {"report.json", "network.geojson", "surface-flow.npz"})

        flow = surface(site)
        barrier = box(600032, 4805978, 600035, 4805989)
        nodes, routes, _, _, _ = make_network(site, classification, [(road.line, road.width)], [barrier],
                                          box(*bounds), flow, [outlet], DrainageConfig())
        self.assertTrue(nodes)
        self.assertTrue(routes)
        self.assertFalse(any(barrier.intersects(LineString(route.coordinates)) for route in routes))

    def test_destination_alone_connects_road_drains_to_clicked_point(self):
        model = graded_road_model()
        destination = [600059, 4805980]
        request = {"destination": destination, "config": {"solve_seconds": 8}}
        with TemporaryDirectory() as tmp:
            report, _, _ = design_drainage(model, request, None, Path(tmp))

        self.assertEqual(report["status"], "feasible")
        self.assertEqual(report["destination"]["point"], destination)
        self.assertEqual(report["destination"]["outlet"], destination)
        self.assertTrue(report["destination"]["estimated"])
        self.assertTrue(box(*report["region"]).covers(Point(destination)))
        outlet, = [node for node in report["design"]["nodes"] if node["kind"] == "outlet"]
        inlets = [node for node in report["design"]["nodes"] if node["kind"] == "inlet"]
        self.assertTrue(inlets)
        self.assertGreater(outlet["flow"], 0)
        self.assertEqual([outlet["x"], outlet["y"]], destination)
        self.assertTrue(any(pipe["end"] == outlet["id"] for pipe in report["design"]["pipes"]))
        road = model.roads[0]
        for inlet in inlets:
            self.assertTrue(road.footprint.covers(Point(inlet["x"], inlet["y"])))
            self.assertGreater(inlet["flow"], 0)

    def test_water_destination_connects_at_bank_and_keeps_manual_settings(self):
        model = graded_road_model()
        pond = box(600054, 4805973, 600061, 4805979)
        model.areas[CellType.WATER] = [SimpleNamespace(footprint=pond)]
        destination = [600058, 4805976]
        request = {
            "destination": destination, "destinationInvert": 97.2, "destinationCapacity": 120,
            "config": {"solve_seconds": 8},
        }
        with TemporaryDirectory() as tmp:
            report, _, _ = design_drainage(model, request, None, Path(tmp))

        self.assertEqual(report["status"], "feasible")
        self.assertEqual(report["destination"]["point"], destination)
        outlet = report["outlets"][0]
        bank = Point(outlet["point"])
        self.assertFalse(pond.intersects(bank))
        self.assertLess(pond.distance(bank), 3)
        self.assertAlmostEqual(outlet["invert"], 97.2)
        self.assertAlmostEqual(outlet["capacity"], 120)
        self.assertFalse(report["destination"]["estimated"])
        self.assertTrue(report["design"]["pipes"])
        self.assertFalse(any(pond.intersects(LineString(pipe["coordinates"])) for pipe in report["design"]["pipes"]))


if __name__ == "__main__":
    unittest.main()
