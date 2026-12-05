"""Generate candidate structures and pipe corridors on the graded site."""

from dataclasses import dataclass
from math import ceil

import numpy as np
from scipy.ndimage import binary_erosion
from scipy.spatial import cKDTree
from shapely import STRtree, get_parts, points, union_all
from shapely.geometry import LineString, Point
from shapely.ops import substring
from shapely.prepared import prep

from .rasterization import CellType


@dataclass(frozen=True)
class Node:
    x: float
    y: float
    ground: float
    kind: str
    cell: int = -1
    invert: float | None = 0
    capacity: float = 0
    section: int = -1


@dataclass(frozen=True)
class PipeRoute:
    start: int
    end: int
    coordinates: tuple
    length: float
    fraction: np.ndarray
    ground: np.ndarray
    mean_ground: float
    offroad: float


def road_sections(road_lines, region, config):
    """Keep separate branches and group long runs into useful coverage sections."""
    parts = [part for line, _ in road_lines for part in get_parts(line.intersection(region))
             if part.geom_type == "LineString" and part.length >= 0.25]
    if not parts:
        return []
    span = max(100, sum(part.length for part in parts) / config.max_inlets)
    branches = [part for part in parts if part.length >= config.inlet_spacing]
    sections = []
    for part in branches or [max(parts, key=lambda line: line.length)]:
        stations = np.linspace(0, part.length, ceil(part.length / span) + 1)
        sections.extend(substring(part, start, end) for start, end in zip(stations[:-1], stations[1:]))
    return sections


def make_network(terrain, classification, road_lines, obstacles, region, runoff, outlets, config, *, search_area=False):
    grid = terrain.grid
    rows, cols = grid.cells_in(region)
    selected = np.zeros(grid.shape, dtype=bool)
    selected[rows, cols] = True
    road = (classification == CellType.ROAD) & terrain.valid
    gutter = road & ~binary_erosion(road, structure=np.ones((3, 3)))
    road_cells = np.flatnonzero(road.ravel() & selected.ravel())
    critical = road_cells[runoff.upstream[road_cells] * 1000 > config.max_road_flow]
    # Include the first point at which a concentrated flow exceeds the road
    # bypass limit. A sag or valley can concentrate flow inside the pavement.
    continuation = np.zeros(road.size, dtype=bool)
    received = runoff.receiver[critical]
    continuation[received[received >= 0]] = True
    entries = critical[~continuation[critical]]
    gutters = np.flatnonzero(gutter.ravel() & selected.ravel() & (runoff.upstream > 0))
    cells = np.union1d(gutters, entries)
    if not cells.size:
        raise ValueError("The drainage box needs to include part of a road and usable elevation.")
    blocked = prep(union_all(obstacles))
    study = prep(region)
    nodes, links, junctions = [], [], {}

    def node_at(point, kind, **fields):
        ground = float(terrain.sample(*point))
        if not np.isfinite(ground):
            return None
        identifier = len(nodes)
        nodes.append(Node(*point, ground, kind, **fields))
        return identifier

    def junction(point):
        key = tuple(round(item, 4) for item in point)
        if key not in junctions:
            junctions[key] = node_at(key, "junction")
        return junctions[key]

    footprint = union_all([line.buffer(width / 2 + 1) for line, width in road_lines])
    edges = set()

    def connect(start, end, line, *, connector=False, two_way=True):
        if start is None or end is None or start == end or (start, end) in edges:
            return False
        length = line.length
        if length < 0.25 or not study.covers(line) or blocked.intersects(line):
            return False
        offroad = float(line.difference(footprint).length) if connector else 0.0
        if not config.allow_offroad and offroad > 0.05:
            # A permitted outlet can tie in within a short verge crossing.
            if nodes[end].kind != "outlet" or offroad > 12:
                return False
        distances = np.linspace(0, length, ceil(length / min(min(grid.cell_size), 2)) + 1)
        points = [line.interpolate(distance).coords[0] for distance in distances]
        ground = terrain.sample(*np.asarray(points).T)
        if not np.isfinite(ground).all():
            return False
        fraction = distances / length
        mean_ground = float(np.dot(np.diff(fraction), (ground[:-1] + ground[1:]) / 2))
        coords = tuple(line.coords)
        links.append(PipeRoute(start, end, coords, length, fraction, ground, mean_ground, offroad))
        edges.add((start, end))
        if two_way:
            links.append(PipeRoute(end, start, coords[::-1], length, fraction, ground[::-1], mean_ground, offroad))
            edges.add((end, start))
        return True

    # Union nodes the centre-lines at intersections. Each connection maintains
    # the surveyed curve between route stations and may be laid either way.
    linework = union_all([line.intersection(region) for line, _ in road_lines])
    spacing = max(config.junction_spacing, linework.length / 85)
    for line in get_parts(linework):
        if line.geom_type != "LineString" or line.length < 0.25:
            continue
        distances = np.linspace(0, line.length, ceil(line.length / spacing) + 1)
        for left, right in zip(distances[:-1], distances[1:]):
            section = substring(line, left, right)
            connect(junction(section.coords[0]), junction(section.coords[-1]), section)
    corridor = [index for index in junctions.values() if index is not None]
    if not corridor:
        raise ValueError("The selected area has no usable road corridor for pipes.")
    xy = lambda index: (nodes[index].x, nodes[index].y)
    tree = cKDTree([xy(index) for index in corridor])

    def add_turn(start, end, location):
        turn = Point(location)
        if not study.covers(turn) or blocked.intersects(turn):
            return False
        middle = node_at(tuple(location), "junction")
        if middle is None:
            return False
        previous = len(links)
        if (connect(start, middle, LineString([xy(start), location]), connector=True, two_way=False)
            and connect(middle, end, LineString([location, xy(end)]), connector=True, two_way=False)):
            return True
        for link in links[previous:]:
            edges.remove((link.start, link.end))
        del links[previous:]
        nodes.pop()
        return False

    for number, outlet in enumerate(outlets, 1):
        point = tuple(outlet["point"])
        hit = Point(point)
        if not study.covers(hit) or blocked.intersects(hit):
            raise ValueError(f"Outlet {number} needs dry ground inside the drainage box, away from buildings and blocked areas.")
        identifier = node_at(point, "outlet", invert=outlet["invert"], capacity=outlet["capacity"] / 1000)
        if identifier is None:
            raise ValueError(f"Outlet {number} needs valid elevation data at its location.")
        if outlet["invert"] is not None:
            depth = nodes[identifier].ground - outlet["invert"]
            if depth < config.cover + min(config.diameters) + 2 * config.wall:
                raise ValueError(f"Outlet {number} is too shallow for the selected pipe size and minimum cover.")
            if depth > config.max_depth:
                raise ValueError(f"Outlet {number} is deeper than the allowed trench depth.")
        nearest = np.atleast_1d(tree.query(point, k=min(4 if search_area else 6, len(corridor)))[1])
        for rank, neighbor in enumerate(nearest):
            start = corridor[neighbor]
            direct = LineString([xy(start), point])
            has_direct = connect(start, identifier, direct, connector=True, two_way=False)
            if not search_area or not config.allow_offroad or rank >= 2 or direct.length < 30:
                continue
            a, b = np.asarray(direct.coords)
            mid = (a + b) / 2
            if has_direct:
                if rank == 0 and direct.length >= 65:
                    # Let the pipe grade change on a long run over uneven terrain.
                    add_turn(start, identifier, mid)
            else:
                dx, dy = (b - a) / direct.length
                offset = np.array([-dy, dx]) * min(direct.length / 4, 55)
                for turn in (mid + offset, mid - offset):
                    if add_turn(start, identifier, turn):
                        break

    x, y = grid.xy(*np.divmod(cells, grid.width))
    candidates = np.column_stack((x, y))
    sections = road_sections(road_lines, region, config) if search_area else []
    groups = STRtree(sections).nearest(points(candidates)) if sections else np.full(len(cells), -1)
    excluded = np.zeros(len(cells), dtype=bool)
    neighbors = cKDTree(candidates)
    # Prefer concentrated flows and low points, then suppress closely spaced
    # counterparts. Only reachable candidates enter the optimization variables.
    score = runoff.upstream[cells] * (1 + np.minimum(runoff.depth[cells], 1))
    entry = np.isin(cells, entries)
    ranked = np.lexsort((-score, ~entry))
    if sections:
        # The highest-flow cell on each branch gets a chance before a second
        # candidate is allocated to the same branch.
        rounds = np.empty(len(cells), dtype=np.int32)
        allocated = np.zeros(len(sections), dtype=np.int32)
        for candidate in ranked:
            section = groups[candidate]
            rounds[candidate] = allocated[section]
            allocated[section] += 1
        ranked = ranked[np.argsort(rounds[ranked], kind="stable")]
    inlets = []
    for candidate in ranked:
        if excluded[candidate] and not entry[candidate]:
            continue
        point = tuple(candidates[candidate])
        section = int(groups[candidate])
        identifier = node_at(point, "inlet", cell=int(cells[candidate]), section=section)
        if identifier is None:
            continue
        before = len(links)
        for neighbor in np.atleast_1d(tree.query(point, k=min(5, len(corridor)))[1]):
            end = corridor[neighbor]
            connect(identifier, end, LineString([point, xy(end)]), connector=True, two_way=False)
        for end in range(len(corridor), identifier):
            if nodes[end].kind == "outlet" and Point(point).distance(Point(xy(end))) <= 35:
                connect(identifier, end, LineString([point, xy(end)]), connector=True, two_way=False)
        if len(links) == before:
            nodes.pop()
            continue
        inlets.append(identifier)
        nearby = np.asarray(neighbors.query_ball_point(point, config.inlet_spacing))
        excluded[nearby[groups[nearby] == section]] = True
        if len(inlets) >= config.max_inlets:
            break

    if config.allow_offroad:
        for position, start in enumerate(corridor):
            for neighbor in np.atleast_1d(tree.query(xy(start), k=min(4, len(corridor)))[1]):
                end = corridor[neighbor]
                if neighbor > position and Point(xy(start)).distance(Point(xy(end))) < spacing * 2:
                    connect(start, end, LineString([xy(start), xy(end)]), connector=True)

    # Drop dead ends without a path to a permitted outlet before solving.
    incoming = [[] for _ in nodes]
    for link in links:
        incoming[link.end].append(link.start)
    pending = [i for i, node in enumerate(nodes) if node.kind == "outlet"]
    reached = set(pending)
    while pending:
        for start in incoming[pending.pop()]:
            if start not in reached:
                reached.add(start)
                pending.append(start)
    return nodes, [link for link in links if link.start in reached and link.end in reached], [
        inlet for inlet in inlets if inlet in reached
    ], road_cells, sections
