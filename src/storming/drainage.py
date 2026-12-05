"""Phase 2 analysis and deliverables, independent of the editor."""

from dataclasses import asdict, replace
import json
from math import ceil, floor, isfinite, sqrt
import zipfile

from affine import Affine
import numpy as np
import rasterio
from rasterio.warp import transform
from scipy.ndimage import binary_erosion
from shapely import distance, intersects_xy, points, union_all
from shapely.geometry import LineString, Point, Polygon, box, mapping
from shapely.ops import nearest_points

from .drainage_network import make_network
from .drainage_optimizer import DrainageConfig, optimize_network
from .ontario import OntarioSite, download_terrain, terrain_source
from .rasterization import CellType
from .surface_flow import analyze_flow
from .terrain import Grid, Terrain, elevation_reader, read_elevations
from .terrain_display import display_payload


MAX_DRAINAGE_CELLS = 650_000


def numbers(values, count, message):
    if not isinstance(values, (tuple, list)) or len(values) != count or any(
        type(value) not in (int, float) or not isfinite(value) or abs(value) > 1e8 for value in values
    ):
        raise ValueError(message)
    return values


def selected_region(request):
    if not isinstance(request, dict):
        raise ValueError("Choose where the water should end up.")
    if request.get("region") is None:
        if "destinationArea" in request:
            raise ValueError("Select a drainage area before drawing the receiving area.")
        return None
    left, bottom, right, top = numbers(request["region"], 4, "Select a drainage area on the map.")
    if not 4 <= right - left <= 4000 or not 4 <= top - bottom <= 4000:
        raise ValueError("Draw a drainage box with sides between 4 and 4,000 m.")
    area = box(left, bottom, right, top)
    if "destinationArea" in request:
        receiving_area(request, area)
    elif "destination" in request:
        point = Point(numbers(request["destination"], 2, "Click a valid water destination on the map."))
        if not area.covers(point):
            raise ValueError("Click inside the drainage box, or draw a larger box.")
    return area


def receiving_area(request, region):
    value = request["destinationArea"]
    message = "Draw a receiving polygon with at least three corners."
    if isinstance(value, dict):
        rings = value.get("coordinates")
        if value.get("type") != "Polygon" or not isinstance(rings, list) or len(rings) != 1:
            raise ValueError(message)
        ring = rings[0]
        if not isinstance(ring, list) or not 4 <= len(ring) <= 501 or ring[0] != ring[-1]:
            raise ValueError(message)
        area = Polygon([numbers(vertex, 2, "Choose valid receiving-area corners.") for vertex in ring])
    else:
        # Older editor sessions and scripts send the bounds of a rectangle.
        left, bottom, right, top = numbers(value, 4, message)
        if left >= right or bottom >= top:
            raise ValueError(message)
        area = box(left, bottom, right, top)
    if not area.is_valid:
        raise ValueError("Keep the receiving polygon's edges from crossing.")
    if area.area < 1:
        raise ValueError("Draw a receiving area of at least 1 m².")
    if not region.covers(area):
        raise ValueError("Draw the receiving area inside the drainage box.")
    return area


def analysis_grid(model, region, location, work, *, selected=False):
    original = model.terrain.grid
    extent = Polygon(original.corners)
    outside = not extent.buffer(0.002).covers(region)
    source_name = terrain_source(location)
    if outside and not source_name:
        raise ValueError("Keep the selected area inside your imported elevation map, or import a wider map.")
    padding = 0 if selected else 120 if source_name else 80
    padded = region.buffer(padding).bounds if padding else region.bounds
    inverse = ~original.transform

    def window(bounds, clip=False):
        left, bottom, right, top = bounds
        cols, rows = zip(*(inverse * point for point in ((left, bottom), (left, top), (right, bottom), (right, top))))
        c0, c1 = floor(min(cols)), ceil(max(cols))
        r0, r1 = floor(min(rows)), ceil(max(rows))
        if clip:
            c0, c1 = max(0, c0), min(original.width, c1)
            r0, r1 = max(0, r0), min(original.height, r1)
        return c0, c1, r0, r1

    # The exact Phase 1 lattice is retained, including sub-metre imports.
    c0, c1, r0, r1 = window(padded, clip=not source_name)
    if (c1 - c0) * (r1 - r0) > MAX_DRAINAGE_CELLS:
        c0, c1, r0, r1 = window(region.bounds, clip=not outside)
    size = (r1 - r0, c1 - c0)
    if min(size) < 3 or size[0] * size[1] > MAX_DRAINAGE_CELLS:
        raise ValueError("Select a smaller drainage area or use a coarser working terrain grid.")
    grid = Grid(size, original.transform * Affine.translation(c0, r0), original.crs)
    raster = model.result.raster
    base = np.full(size, np.nan)
    valid = np.zeros(size, dtype=bool)
    classification = np.zeros(size, dtype=np.uint8)
    extension = None
    if c0 < 0 or r0 < 0 or c1 > original.width or r1 > original.height:
        try:
            request = OntarioSite.extent(grid.crs.to_string(), grid.bounds, max(size), maximum=8000)
            path = work / "surrounding.tif"
            extension = download_terrain(request, path, source_name=source_name)
            with rasterio.open(path) as source, elevation_reader(source, grid) as reader:
                base, valid = read_elevations(reader, source)
        except (OSError, ValueError, rasterio.errors.RasterioError):
            if outside:
                raise ValueError("Ontario elevation could not extend the selected area. Try again or choose a smaller area.")
    rc, rr = max(c0, 0), max(r0, 0)
    ec, er = min(c1, original.width), min(r1, original.height)
    if ec > rc and er > rr:
        window = np.s_[rr:er, rc:ec]
        target = np.s_[rr - r0:er - r0, rc - c0:ec - c0]
        base[target] = raster.elevation[window]
        valid[target] = model.terrain.valid[window]
        classification[target] = raster.classification[window]
    return Terrain(grid, base, valid), classification, extension


def pond_constraints(terrain, flow, inside, config):
    """Report topographic storage and bound constant-storm bypass into deep pools."""
    ponds, summaries = [], []
    z = terrain.elevation.ravel()
    duration = config.duration * 60
    cells = np.flatnonzero(flow.basins)
    cells = cells[np.argsort(flow.basins[cells], kind="stable")]
    groups = np.split(cells, np.flatnonzero(np.diff(flow.basins[cells])) + 1) if cells.size else []
    pools = []
    for pool in groups:
        exits = pool[(flow.receiver[pool] < 0) | (flow.basins[flow.receiver[pool]] != flow.basins[pool[0]])]
        pools.append((int(flow.basins[pool[0]]), pool, exits, float(flow.depth[pool].max()), False))
    for index, root in enumerate(flow.closed, 1):
        pool = np.flatnonzero(flow.root == root)
        pools.append((-index, pool, np.array([root]), None, True))
    for identifier, pool, exits, depth, closed in pools:
        if not len(exits) or not inside[pool].any():
            continue
        lowest = int(pool[np.argmin(z[pool])])
        level = z[lowest] + config.max_ponding
        safe_volume = np.maximum(0, level - z[pool]).sum() * flow.cell_area
        spill_volume = float(flow.depth[pool].sum() * flow.cell_area) if not closed else None
        volume = float(flow.upstream[exits].sum() * duration)
        if closed or depth > config.max_ponding:
            ponds.append((exits, safe_volume / duration))
        x, y = terrain.grid.xy(*divmod(lowest, terrain.grid.width))
        summaries.append({
            "id": identifier, "point": [float(x), float(y)], "spill_depth": depth,
            "spill_storage": spill_volume, "allowed_storage": float(safe_volume),
            "natural_storm_volume": volume, "closed": closed,
            "natural_overflow": max(0, volume - spill_volume) if not closed else 0,
            "exits": exits.tolist(),
        })
    return ponds, summaries


def validate(best, runoff, road_cells, ponds, forbidden, config, *, enforce_surface=True):
    nodes = {node["id"]: node for node in best["nodes"]}
    incoming = dict.fromkeys(nodes, 0.0)
    outgoing = incoming.copy()
    next_node = {i: set() for i in nodes}
    for pipe in best["pipes"]:
        start, end = pipe["start"], pipe["end"]
        slope = (pipe["start_invert"] - pipe["end_invert"]) / pipe["length"]
        incoming[end] += pipe["flow"]
        outgoing[start] += pipe["flow"]
        next_node[start].add(end)
        if (slope <= 0 or not config.min_grade - 1e-7 <= slope <= config.max_grade + 1e-7
            or abs(slope - pipe["slope"]) > 1e-8
            or abs(nodes[start]["invert"] - pipe["start_invert"]) > 1e-6
            or abs(nodes[end]["invert"] - pipe["end_invert"]) > 1e-6
            or pipe["min_cover"] < config.cover - 1e-5 or pipe["max_depth"] > config.max_depth + 1e-5
            or pipe["flow"] > pipe["capacity"] + 1e-8 or forbidden.intersects(LineString(pipe["coordinates"]))):
            raise ValueError("The proposed pipes did not pass the slope, cover, capacity and obstacle checks.")
    reachable = {i for i, n in nodes.items() if n["kind"] == "outlet"}
    fractions = {}
    selected = {nodes[i]["cell"]: i for i in best["captured"]}
    available = runoff.local.copy()
    for cell in runoff.order[::-1]:
        if cell in selected:
            capture = best["captured"][selected[cell]]
            if capture > available[cell] + 1e-8 or capture > config.intake / 1000 + 1e-8:
                raise ValueError("An inlet exceeded its available runoff or intake capacity.")
            fractions[cell] = min(1.0, capture / max(available[cell], 1e-12))
            available[cell] -= capture
        receiver = runoff.receiver[cell]
        if receiver >= 0:
            available[receiver] += available[cell]
    for i in sorted(nodes, key=lambda n: nodes[n]["invert"]):
        node = nodes[i]
        if node["kind"] == "outlet":
            if incoming[i] > node["capacity"] + 1e-8 or outgoing[i] > 1e-8:
                raise ValueError("A permitted outlet would exceed its discharge capacity.")
            node["flow"] = incoming[i]
            continue
        if abs(incoming[i] + best["captured"].get(i, 0) - outgoing[i]) > 1e-8:
            raise ValueError("The proposed network did not conserve water at every structure.")
        if not next_node[i] or not next_node[i] <= reachable:
            raise ValueError("A proposed drainage structure has no gravity path to a permitted outlet.")
        reachable.add(i)
    collection, catchments, remaining = runoff.inlet_catchments(list(fractions), list(fractions.values()))
    if enforce_surface and ((remaining[road_cells] > config.max_road_flow / 1000 + 1e-8).any() or any(
        remaining[cells].sum() > cap + 1e-8 for cells, cap in ponds
    )):
        raise ValueError("The proposed network exceeded a surface runoff or ponding limit.")
    for cell, node in selected.items():
        area, peak = collection[cell]
        nodes[node].update(catchment_area=float(area), flow=float(peak))
    return catchments, remaining


def visualization(terrain, flow, catchments, remaining):
    grid = terrain.grid
    display = grid.for_display(185)
    rows = np.minimum(grid.height - 1, ((np.arange(display.height) + 0.5) * grid.height / display.height).astype(int))
    cols = np.minimum(grid.width - 1, ((np.arange(display.width) + 0.5) * grid.width / display.width).astype(int))
    sample = rows[:, None] * grid.width + cols
    preview = display_payload(grid, display, terrain.elevation.ravel()[sample], terrain.valid.ravel()[sample])
    vectors = []
    step = max(1, max(display.shape) // 30)
    for cell in sample[::step, ::step].ravel():
        target = flow.receiver[cell]
        if target >= 0:
            x, y = grid.xy(*divmod(cell, grid.width))
            tx, ty = grid.xy(*divmod(target, grid.width))
            vectors.append([float(x), float(y), float(tx - x), float(ty - y)])
    return {
        "terrain": preview, "arrows": vectors,
        "accumulation": (remaining[sample].ravel() * 1000).round(3).tolist(),
        "catchments": catchments[sample].ravel().tolist(),
        "ponding": flow.depth[sample].ravel().round(3).tolist(),
    }


def export_design(path, terrain, classification, flow, remaining, catchments, report):
    crs = terrain.grid.crs.to_string()
    shape = terrain.grid.shape
    design = report.get("design") or {"pipes": [], "nodes": []}
    features = []
    for index, pipe in enumerate(design["pipes"], 1):
        x, y = zip(*pipe["coordinates"])
        lng, lat = transform(crs, "EPSG:4326", x, y)
        line = LineString(pipe["coordinates"])
        elevations = [pipe["start_invert"] + line.project(Point(point)) / line.length *
                      (pipe["end_invert"] - pipe["start_invert"]) for point in pipe["coordinates"]]
        features.append({"type": "Feature", "id": f"pipe-{index}", "geometry": {
            "type": "LineString", "coordinates": list(zip(lng, lat, elevations)),
        }, "properties": {key: value for key, value in pipe.items() if key != "coordinates"}})
    for node in design["nodes"]:
        lng, lat = transform(crs, "EPSG:4326", [node["x"]], [node["y"]])
        features.append({"type": "Feature", "id": f"structure-{node['id']}", "geometry": {
            "type": "Point", "coordinates": [lng[0], lat[0], node["invert"]],
        }, "properties": node})
    grids = path.with_suffix(".npz")
    np.savez_compressed(
        grids, elevation=terrain.elevation, valid=terrain.valid, classification=classification,
        transform=np.asarray(terrain.grid.transform[:6]), crs=crs, flow_direction=flow.direction.reshape(shape),
        receiver=flow.receiver.reshape(shape), gradient=flow.gradient.reshape(shape),
        upstream_area_m2=flow.area.reshape(shape), catchment=catchments.reshape(shape),
        natural_runoff_m3s=flow.upstream.reshape(shape), bypass_m3s=remaining.reshape(shape),
        depression_depth_m=flow.depth.reshape(shape), depression_id=flow.basins.reshape(shape),
    )
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("report.json", json.dumps(report, indent=2, allow_nan=False))
            archive.writestr("network.geojson", json.dumps({"type": "FeatureCollection", "features": features}))
            archive.write(grids, "surface-flow.npz", compress_type=zipfile.ZIP_STORED)
    finally:
        grids.unlink(missing_ok=True)


def destination_region(model, point, location):
    extent = Polygon(model.terrain.grid.corners)
    roads = [road.footprint for road in model.roads]
    if not roads:
        raise ValueError("Draw or import a road before choosing where the water ends up.")
    region = box(*union_all([point, *roads]).buffer(25).bounds)
    if not terrain_source(location):
        if not extent.covers(point):
            raise ValueError("Choose a destination on the elevation map.")
        region = region.intersection(extent)
    return region


def destination_outlet(point, model, terrain, region, obstacles):
    water = union_all([area.footprint for area in model.areas.get(CellType.WATER, ())])
    if not water.covers(point):
        if any(obstacle.covers(point) for obstacle in obstacles):
            raise ValueError("Choose a destination outside buildings and blocked areas.")
        return point
    # Put the pipe end on dry ground near the receiving water, on the side
    # nearest the road. The clicked point remains the destination on the map.
    bank = water.buffer(max(0.35, min(terrain.grid.cell_size) * 0.55), quad_segs=4)
    shore = next((part.exterior for part in getattr(bank, "geoms", (bank,)) if part.covers(point)), None)
    if shore is None:
        raise ValueError("Choose a spot at the edge of the water.")
    roads = union_all([road.line.intersection(region) for road in model.roads])
    forbidden = union_all(obstacles)
    candidates = []
    for anchor in [roads, point]:
        if anchor.is_empty:
            continue
        nearest = nearest_points(shore, anchor)[0]
        station = shore.project(nearest)
        for offset in (0, -3, 3, -8, 8, -15, 15):
            candidate = shore.interpolate((station + offset) % shore.length)
            if (region.covers(candidate) and not forbidden.intersects(candidate)
                and np.isfinite(terrain.sample(candidate.x, candidate.y))):
                candidates.append(candidate)
    if not candidates:
        raise ValueError("No usable ground was found at this bank. Choose a point on dry ground beside the water.")
    def bank_score(candidate):
        route_end = nearest_points(roads, candidate)[0] if not roads.is_empty else candidate
        direct = LineString([route_end, candidate])
        return (forbidden.intersects(direct), candidate.distance(roads) + candidate.distance(point) * 0.5)

    return min(candidates, key=bank_score)


def area_outlets(area, terrain, model, roads, obstacles, invert, capacity, config):
    """Sample dry sites across the marked area or along its bank."""
    water = union_all([feature.footprint for feature in model.areas.get(CellType.WATER, ())])
    at_bank = water.intersection(area).area > 0
    forbidden = union_all(obstacles)
    usable = area.difference(forbidden)
    if at_bank:
        usable = usable.intersection(water.buffer(max(2, max(terrain.grid.cell_size) * 2)))
    if usable.is_empty:
        message = "Include some dry ground along the bank in the receiving area." if at_bank else (
            "The receiving area needs open ground away from buildings and blocked areas."
        )
        raise ValueError(message)

    grid = terrain.grid
    rows, cols = grid.cells_in(usable)
    keep = terrain.valid[rows, cols]
    rows, cols = rows[keep], cols[keep]
    if len(rows) > 6000:
        stride = ceil(sqrt(len(rows) / 6000))
        keep = (rows % stride == rows[0] % stride) & (cols % stride == cols[0] % stride)
        rows, cols = rows[keep], cols[keep]
    xy = np.column_stack(grid.xy(rows, cols))
    road_lines = union_all([line for line, _ in roads])
    if road_lines.is_empty:
        raise ValueError("Include part of a road in the drainage box.")
    nearest = nearest_points(usable, road_lines)[0]
    # A small selection or a narrow bank strip can sit between raster centres.
    xy = np.vstack((xy, nearest.coords[0], usable.representative_point().coords[0]))
    z = terrain.sample(*xy.T)
    keep = np.isfinite(z) & ~intersects_xy(forbidden, *xy.T)
    xy, z = xy[keep], z[keep]
    if not len(z):
        raise ValueError("The receiving area has no usable elevation. Include a strip of land or bank.")
    if invert is not None:
        depth = z - invert
        keep = (depth >= config.cover + min(config.diameters) + 2 * config.wall) & (depth <= config.max_depth)
        xy, z = xy[keep], z[keep]
        if not len(z):
            raise ValueError("The entered pipe-bottom elevation is outside the cover and depth limits across the receiving area.")
    distance_to_road = distance(points(xy), road_lines)
    order = list(dict.fromkeys([
        int(np.argmin(distance_to_road)), int(np.argmin(z)),
        *np.argsort(distance_to_road + 6 * (z - z.min()), kind="stable").tolist(),
    ]))
    left, bottom, right, top = area.bounds
    spacing = max(min(grid.cell_size) * 0.4, min(right - left, top - bottom) / 5)
    candidates = []
    for index in order:
        point = xy[index]
        if any(np.linalg.norm(point - item["point"]) < spacing for item in candidates):
            continue
        candidates.append({"point": point.tolist(), "invert": invert, "capacity": capacity})
        if len(candidates) == 8:
            break
    return candidates, at_bank


def design_drainage(model, request, location, work):
    if not isinstance(request, dict):
        raise ValueError("Choose where the water should end up.")
    destination = None
    point = None
    if "destination" in request and "destinationArea" not in request:
        point = Point(numbers(request["destination"], 2, "Click a valid water destination on the map."))
    region = selected_region(request)
    selected = region is not None
    if point is not None and not selected:
        region = destination_region(model, point, location)
    elif not selected:
        raise ValueError("Select a drainage area on the map.")
    bounds = region.bounds
    receiving = receiving_area(request, region) if "destinationArea" in request else None
    guided = point is not None or receiving is not None
    if not 4 <= bounds[2] - bounds[0] <= 4000 or not 4 <= bounds[3] - bounds[1] <= 4000:
        raise ValueError("Choose a drainage area with sides between 4 and 4,000 m.")
    if point is not None and not region.covers(point):
        raise ValueError("Click inside the drainage box, or draw a larger box.")
    config = DrainageConfig.read(request.get("config", {}), destination=guided)
    if receiving is not None:
        config = replace(config, allow_offroad=True)
    if not guided:
        outlets = request.get("outlets")
        if not isinstance(outlets, list) or not 1 <= len(outlets) <= 12:
            raise ValueError("Place at least one permitted outlet and enter its invert elevation and capacity.")
        for outlet in outlets:
            if not isinstance(outlet, dict):
                raise ValueError("Check the permitted outlet locations.")
            numbers(outlet.get("point"), 2, "Choose a valid outlet location.")
            _, cap = numbers([outlet.get("invert"), outlet.get("capacity")], 2, "Enter each outlet's invert elevation and capacity.")
            if cap <= 0:
                raise ValueError("Each permitted outlet needs a positive capacity.")
    else:
        invert = request.get("destinationInvert")
        capacity = request.get("destinationCapacity")
        if invert is not None:
            numbers([invert], 1, "Enter a valid pipe-bottom elevation.")
        if capacity is not None and numbers([capacity], 1, "Enter a valid discharge capacity.")[0] <= 0:
            raise ValueError("Enter a discharge capacity greater than zero.")
    terrain, classification, extension = analysis_grid(model, region, location, work, selected=selected)
    grid = terrain.grid
    inside = np.zeros(grid.shape, dtype=bool)
    inside[grid.cells_in(region)] = True
    if not (terrain.valid & inside).any():
        raise ValueError("This selection contains no valid terrain elevations.")
    boundary = None
    if selected:
        boundary = inside & ~binary_erosion(inside, structure=np.ones((3, 3)))
        terrain.valid[~inside] = False
        classification[~inside] = CellType.UNCLASSIFIED
    roofs = np.zeros(grid.shape, dtype=bool)
    for house in model.houses:
        roofs[grid.cells_in(house.footprint)] = True
    coefficients = np.full(grid.shape, config.ground_coefficient)
    coefficients[classification == CellType.ROAD] = config.road_coefficient
    coefficients[classification == CellType.WATER] = config.water_coefficient
    flow = analyze_flow(terrain, roofs, classification == CellType.BLOCKING, coefficients, config.rainfall,
                        boundary=boundary)
    ponds, summaries = pond_constraints(terrain, flow, inside.ravel(), config)
    roads = [(road.line, road.width) for road in model.roads]
    obstacles = [house.footprint for house in model.houses]
    obstacles += [area.footprint for areas in model.areas.values() for area in areas]
    if guided and capacity is None:
        capacity = max(0.001, float(flow.local.sum()) * 1000)
        estimated = True
    elif guided:
        estimated = invert is None
    if receiving is not None:
        outlets, at_bank = area_outlets(receiving, terrain, model, roads, obstacles, invert, capacity, config)
        destination = {"area": receiving.bounds, "geometry": mapping(receiving), "outlet": None,
                       "candidates": len(outlets), "at_bank": at_bank, "estimated": estimated}
    elif point is not None:
        end = destination_outlet(point, model, terrain, region, obstacles)
        if not np.isfinite(terrain.sample(end.x, end.y)):
            raise ValueError("Choose a destination where the map has usable elevation.")
        outlets = [{
            "point": [end.x, end.y], "invert": invert,
            "capacity": capacity,
        }]
        destination = {"point": [point.x, point.y], "outlet": outlets[0]["point"],
                       "estimated": estimated}
    nodes, routes, inlets, road_cells, sections = make_network(
        terrain, classification, roads, obstacles, region, flow, outlets, config, search_area=receiving is not None,
    )
    natural_peak = float(flow.upstream[road_cells].max())
    capture_goal = natural_peak * 1000 if destination is not None else None
    if receiving is not None and inlets:
        capture_goal = sum(min(config.intake, float(flow.upstream[nodes[i].cell]) * 1000) for i in inlets)
    baseline, best, status = optimize_network(nodes, routes, inlets, road_cells,
                                              ponds if destination is None else [], flow, config,
                                              capture_goal=capture_goal)
    remaining, catchments = flow.upstream, flow.root
    if best is not None:
        inlet_catchments, remaining = validate(best, flow, road_cells, ponds, union_all(obstacles), config,
                                               enforce_surface=destination is None)
        catchments = np.where(inlet_catchments >= 0, inlet_catchments, flow.root)
        if destination is not None:
            selected_outlets = [
                {"point": [node["x"], node["y"]], "invert": node["invert"],
                 "capacity": node["capacity"] * 1000, "flow": node["flow"]}
                for node in best["nodes"] if node["kind"] == "outlet"
            ]
            primary = max(selected_outlets, key=lambda outlet: outlet["flow"])
            destination.update(outlet=primary["point"], invert=primary["invert"],
                               capacity=sum(outlet["capacity"] for outlet in selected_outlets),
                               flow=sum(outlet["flow"] for outlet in selected_outlets), outlets=selected_outlets)
    served = set(best["served_sections"]) if best is not None else set()
    road_peak = float(remaining[road_cells].max())
    surface_limits_met = road_peak <= config.max_road_flow / 1000 + 1e-8 and all(
        remaining[cells].sum() <= limit + 1e-8 for cells, limit in ponds
    )
    for summary in summaries:
        volume = float(remaining[summary.pop("exits")].sum() * config.duration * 60)
        summary["bypass_storm_volume"] = volume
        if summary["spill_storage"] is not None:
            summary["bypass_overflow"] = max(0, volume - summary["spill_storage"])
    report = {
        "status": status, "crs": grid.crs.to_string(), "region": bounds, "outlets": outlets,
        "destination": destination, "surface_limits_met": surface_limits_met,
        "road_surface": "existing" if model.result.report.get("road_fit_problem") else "fitted",
        "road_fit_problem": model.result.report.get("road_fit_problem"),
        "skipped_import_features": len(model.result.report.get("roads_without_usable_centreline", ())),
        "road_coverage": {"served": len(served), "total": len(sections), "unserved": [
            list(section.coords) for index, section in enumerate(sections) if index not in served
        ]} if sections else None,
        "routing_issue": ("road_only" if not config.allow_offroad else "no_connection") if not inlets else None,
        "baseline": {key: baseline[key] for key in ("cost", "length", "excavation", "structure_count")} if baseline else None,
        "design": best, "config": asdict(config), "units": {"flow": "m³/s", "length": "m", "volume": "m³", "cost": "CAD"},
        "ponds": summaries, "terrain_extension": extension,
        "region_coverage": float(terrain.valid[inside].mean()), "candidate_inlets": len(inlets),
        "candidate_routes": len(routes), "natural_road_peak": natural_peak,
        "remaining_road_peak": road_peak,
        "checks": ["gravity connectivity", "flow conservation", "Manning capacity", "slope", "cover",
                   "trench depth", "prohibited areas",
                   *(["surface bypass", "ponding"] if surface_limits_met else [])] if best is not None else [],
    }
    return report, visualization(terrain, flow, catchments, remaining), (terrain, classification, flow, remaining, catchments)
