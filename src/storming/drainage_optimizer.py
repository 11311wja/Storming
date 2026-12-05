"""Joint gravity network and surface capture design using mixed-integer optimization."""

from dataclasses import asdict, dataclass, fields, replace
from heapq import heappop, heappush
from math import isfinite, pi
from time import monotonic

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_array


@dataclass(frozen=True)
class DrainageConfig:
    rainfall: float = 50
    duration: float = 15
    ground_coefficient: float = 0.30
    road_coefficient: float = 0.90
    water_coefficient: float = 1.0
    max_road_flow: float = 20
    max_ponding: float = 0.15
    intake: float = 35
    diameters: tuple = (0.25, 0.30, 0.375, 0.45, 0.60, 0.75)
    min_grade: float = 0.003
    max_grade: float = 0.10
    cover: float = 1.0
    max_depth: float = 8
    roughness: float = 0.013
    wall: float = 0.05
    inlet_spacing: float = 14
    junction_spacing: float = 35
    max_inlets: int = 36
    allow_offroad: bool = False
    inlet_cost: float = 3200
    manhole_cost: float = 5500
    outlet_cost: float = 2200
    pipe_cost: float = 240
    excavation_cost: float = 45
    backfill_cost: float = 38
    road_corridor_cost: float = 0
    offroad_cost: float = 50
    solve_seconds: int = 45

    @classmethod
    def routing_defaults(cls):
        return cls(solve_seconds=20, max_inlets=64, allow_offroad=True)

    @classmethod
    def read(cls, values, *, destination=False):
        if not isinstance(values, dict):
            raise ValueError("Check the drainage settings.")
        defaults = cls.routing_defaults() if destination else cls()
        parsed = {}
        for field in fields(cls):
            key = field.name
            default = getattr(defaults, key)
            raw = values.get(key, default)
            message = f"Check the drainage setting for {key.replace('_', ' ')}."
            if isinstance(default, bool):
                if type(raw) is not bool:
                    raise ValueError(message)
            elif key == "diameters":
                if not isinstance(raw, (tuple, list)) or not 1 <= len(raw) <= 12:
                    raise ValueError(message)
                if any(type(d) not in (int, float) or not 0.05 <= d <= 4 for d in raw):
                    raise ValueError(message)
                raw = tuple(sorted(set(raw)))
            elif (type(raw) not in (int, float) or not isfinite(raw) or raw < 0 or raw > 1e7
                  or key in {"max_inlets", "solve_seconds"} and type(raw) is not int):
                raise ValueError(message)
            parsed[key] = raw
        config = cls(**parsed)
        if (min(config.ground_coefficient, config.road_coefficient, config.water_coefficient) < 0
            or max(config.ground_coefficient, config.road_coefficient, config.water_coefficient) > 1
            or not 0 < config.min_grade < config.max_grade <= 1
            or not 0 < config.roughness <= 0.2
            or not 0 < config.duration <= 1440
            or not 0 < config.rainfall <= 1000
            or config.max_depth <= config.cover + min(config.diameters) + 2 * config.wall
            or not 1 <= config.max_inlets <= 100
            or config.min_grade < 0.0001
            or not 5 <= config.solve_seconds <= 300
            or min(config.inlet_spacing, config.junction_spacing) < 2
            or min(config.intake, config.cover) <= 0):
            raise ValueError("Check runoff coefficients, pipe slopes, cover, trench depth and storm settings.")
        return config


class LinearModel:
    def __init__(self):
        self.lo, self.hi, self.integer = [], [], []
        self.cost, self.simple = [], []
        self.rows, self.cols, self.values = [], [], []
        self.lower, self.upper = [], []

    def var(self, high, *, low=0, binary=False, cost=0, simple=0):
        index = len(self.lo)
        self.lo.append(low)
        self.hi.append(high)
        self.integer.append(int(binary))
        self.cost.append(cost)
        self.simple.append(simple)
        return index

    def row(self, terms, low=-np.inf, high=np.inf):
        for col, value in terms:
            if value:
                self.rows.append(len(self.lower))
                self.cols.append(col)
                self.values.append(value)
        self.lower.append(low)
        self.upper.append(high)

    def solve(self, objective, seconds):
        matrix = coo_array(
            (self.values, (self.rows, self.cols)), shape=(len(self.lower), len(self.lo)),
        ).tocsc()
        return milp(
            objective, integrality=self.integer, bounds=Bounds(self.lo, self.hi),
            constraints=LinearConstraint(matrix, self.lower, self.upper),
            options={"time_limit": seconds, "mip_rel_gap": 0.015},
        )


def manning(diameter, grade, roughness):
    return pi * diameter ** 2 / 4 * (diameter / 4) ** (2 / 3) * grade ** 0.5 / roughness


def routing_costs(pipe, config):
    offroad = min(pipe.offroad, pipe.length)
    return {
        "road_corridor": (pipe.length - offroad) * config.road_corridor_cost,
        "offroad": offroad * config.offroad_cost,
    }


def quantities(pipe, diameter, start, end, config):
    outside = diameter + 2 * config.wall
    width = outside + 0.6
    excavation = width * pipe.length * (pipe.mean_ground - (start + end) / 2 + 0.15)
    backfill = excavation - pi * outside ** 2 / 4 * pipe.length
    return {
        "pipe": pipe.length * config.pipe_cost * diameter / 0.3,
        "excavation": excavation * config.excavation_cost,
        "backfill": backfill * config.backfill_cost,
        **routing_costs(pipe, config),
    }, excavation, backfill, pi * (outside ** 2 - diameter ** 2) / 4 * pipe.length


def outlet_tree(nodes, routes, inlets, runoff, config):
    """Find a small set of promising, shared paths back from the outlet."""
    incoming = [[] for _ in nodes]
    outer = min(config.diameters) + 2 * config.wall
    lower = [n.invert if n.kind == "outlet" and n.invert is not None else n.ground - config.max_depth for n in nodes]
    upper = [n.invert if n.kind == "outlet" and n.invert is not None else n.ground - config.cover - outer for n in nodes]
    for i, route in enumerate(routes):
        start, end = route.start, route.end
        if (upper[start] - lower[end] < route.length * config.min_grade
            or lower[start] - upper[end] > route.length * config.max_grade):
            continue
        high = np.minimum(route.ground - config.cover - outer,
                          upper[start] * (1 - route.fraction) + upper[end] * route.fraction)
        low = lower[start] * (1 - route.fraction) + lower[end] * route.fraction
        if (high < np.maximum(low, route.ground - config.max_depth)).any():
            continue
        placement = sum(routing_costs(route, config).values()) / max(1, config.pipe_cost)
        weight = route.length + placement + max(0, nodes[end].ground - nodes[start].ground) * 6
        incoming[end].append((i, weight))
    distances = [np.inf] * len(nodes)
    next_route = {}
    queue = []
    for i, node in enumerate(nodes):
        if node.kind == "outlet":
            distances[i] = 0
            heappush(queue, (0, i))
    while queue:
        cost, end = heappop(queue)
        if cost > distances[end]:
            continue
        for index, weight in incoming[end]:
            start = routes[index].start
            if cost + weight < distances[start]:
                distances[start] = cost + weight
                next_route[start] = index
                heappush(queue, (cost + weight, start))
    candidates = [i for i in inlets if i in next_route]
    candidates.sort(key=lambda i: -min(config.intake, runoff.upstream[nodes[i].cell] * 1000) / (30 + distances[i]) ** 0.65)
    paths = {}
    for inlet in candidates:
        node = inlet
        path = []
        while node in next_route:
            index = next_route[node]
            path.append(index)
            node = routes[index].end
        paths[inlet] = path
    return paths


def terrain_envelopes(route):
    """Return the ground points that can constrain a straight pipe invert."""
    fraction, ground = route.fraction, route.ground
    lower, upper = [], []
    for index in range(len(fraction)):
        for envelope, sign in ((lower, 1), (upper, -1)):
            while len(envelope) >= 2:
                a, b = envelope[-2:]
                cross = ((fraction[b] - fraction[a]) * (ground[index] - ground[a])
                         - (fraction[index] - fraction[a]) * (ground[b] - ground[a]))
                if sign * cross > 0:
                    break
                envelope.pop()
            envelope.append(index)
    return lower, upper


def summarize_design(nodes, installed, captured, config, gap=None):
    structures = {}
    pipes = []
    structure_costs = {"inlet": config.inlet_cost, "junction": config.manhole_cost, "outlet": config.outlet_cost}
    breakdown = dict.fromkeys((*structure_costs, "pipe", "excavation", "backfill", "road_corridor", "offroad"), 0.0)
    for route, diameter, z1, z2, flow in installed:
        for index, invert in ((route.start, z1), (route.end, z2)):
            if index not in structures:
                structures[index] = {**asdict(nodes[index]), "id": index, "invert": invert}
                breakdown[nodes[index].kind] += structure_costs[nodes[index].kind]
        grade = (z1 - z2) / route.length
        costs, excavation, backfill, material = quantities(route, diameter, z1, z2, config)
        for key, cost in costs.items():
            breakdown[key] += cost
        depths = route.ground - (z1 + route.fraction * (z2 - z1))
        pipes.append({
            "start": route.start, "end": route.end, "coordinates": route.coordinates,
            "start_invert": z1, "end_invert": z2, "slope": grade,
            "diameter": diameter, "length": route.length, "flow": flow,
            "offroad_length": min(route.offroad, route.length),
            "capacity": manning(diameter, max(0, grade), config.roughness),
            "min_cover": float(depths.min() - diameter - 2 * config.wall), "max_depth": float(depths.max()),
            "excavation": excavation, "backfill": backfill, "material": material, "cost": sum(costs.values()),
        })
    return {
        "nodes": list(structures.values()), "pipes": pipes, "captured": captured, "costs": breakdown,
        "served_sections": sorted({nodes[node].section for node in captured if nodes[node].section >= 0}),
        "cost": sum(breakdown.values()), "length": sum(pipe["length"] for pipe in pipes),
        "excavation": sum(pipe["excavation"] for pipe in pipes),
        "backfill": sum(pipe["backfill"] for pipe in pipes), "material": sum(pipe["material"] for pipe in pipes),
        "structure_count": len(structures), "gap": gap,
    }


def minimum_collection(available, intake):
    """Require meaningful capture when counting a section as connected, in L/s."""
    return max(0.001, min(0.5, intake * 0.1, available * 0.2))


def seed_forest(nodes, routes, paths, runoff, config, seconds):
    """Grow a gravity-feasible network one road section at a time."""
    deadline = monotonic() + seconds
    events = sorted(paths, key=lambda i: nodes[i].cell)
    downstream, lateral = runoff.events([nodes[i].cell for i in events])
    inflows = [[] for _ in events]
    for i, target in enumerate(downstream):
        if target >= 0:
            inflows[target].append(i)
    upper_capture = {i: min(config.intake, float(runoff.upstream[nodes[i].cell]) * 1000) for i in paths}
    sections = {}
    for inlet in paths:
        sections.setdefault(nodes[inlet].section, []).append(inlet)
    all_links = set().union(*paths.values()) if paths else set()
    envelopes = {i: terrain_envelopes(routes[i]) for i in all_links}

    def fit(inlets, links, diameter):
        model = LinearModel()
        supply = sum(upper_capture[i] for i in inlets)
        outer = diameter + 2 * config.wall
        datum = min(nodes[i].ground for i in inlets)
        captures = {i: model.var(upper_capture[i], low=min(upper_capture[i], minimum_collection(
            float(runoff.upstream[nodes[i].cell]) * 1000, config.intake,
        ))) for i in inlets}
        bypass = [model.var(float(runoff.upstream[nodes[i].cell]) * 1000) for i in events]
        for i, node in enumerate(events):
            terms = [(bypass[i], 1), *((bypass[j], -1) for j in inflows[i])]
            if node in captures:
                terms.append((captures[node], 1))
            model.row(terms, low=lateral[i] * 1000, high=lateral[i] * 1000)
        joint = {index for i in links for index in (routes[i].start, routes[i].end)}
        elevations = {}
        balance = {node: [] for node in joint}
        for index in joint:
            node = nodes[index]
            low, high = node.ground - config.max_depth - datum, node.ground - config.cover - outer - datum
            if node.kind == "outlet" and node.invert is not None:
                if not low <= node.invert - datum <= high + 1e-8:
                    return None
                low = high = node.invert - datum
            elevations[index] = model.var(high, low=low)
        flows = {}
        slopes = np.geomspace(config.min_grade, config.max_grade, 6)
        capacities = [manning(diameter, grade, config.roughness) * 1000 for grade in slopes]
        for i in links:
            route = routes[i]
            up, down = elevations[route.start], elevations[route.end]
            flow = model.var(supply, low=min(0.001, supply))
            flows[i] = flow
            balance[route.start].append((flow, 1))
            balance[route.end].append((flow, -1))
            model.row([(up, 1), (down, -1)], low=config.min_grade * route.length, high=config.max_grade * route.length)
            limits = envelopes[i]
            for index in limits[0]:
                f = route.fraction[index]
                model.row([(up, 1-f), (down, f)], high=route.ground[index] - datum - config.cover - outer)
            for index in limits[1]:
                f = route.fraction[index]
                model.row([(up, 1-f), (down, f)], low=route.ground[index] - datum - config.max_depth)
            for left, right, ql, qr in zip(slopes[:-1], slopes[1:], capacities[:-1], capacities[1:]):
                a = (qr - ql) / ((right - left) * route.length)
                model.row([(flow, 1), (up, -a), (down, a)], high=ql-a*left*route.length)
        for node, terms in balance.items():
            if node in captures:
                terms.append((captures[node], -1))
            model.row(terms, low=-nodes[node].capacity * 1000 if nodes[node].kind == "outlet" else 0, high=0)
        objective = np.zeros(len(model.lo))
        objective[list(captures.values())] = -1
        solution = model.solve(objective, max(0.05, deadline - monotonic())).x
        if solution is None:
            return None
        installed = [(routes[i], diameter, solution[elevations[routes[i].start]] + datum,
                      solution[elevations[routes[i].end]] + datum, solution[flows[i]] / 1000) for i in links]
        return summarize_design(nodes, installed, {i: solution[v] / 1000 for i, v in captures.items()}, config)

    inlets, links = set(), set()
    best = None
    diameter = min(config.diameters)
    for candidates in sections.values():
        for inlet in candidates:
            if monotonic() >= deadline:
                return best
            proposed = links.union(paths[inlet])
            design = fit(inlets | {inlet}, proposed, diameter)
            if design is not None:
                inlets.add(inlet)
                links = proposed
                best = design
                break
    for diameter in sorted(config.diameters)[1:]:
        if not inlets or monotonic() >= deadline:
            break
        design = fit(inlets, links, diameter)
        if design is not None and sum(design["captured"].values()) > sum(best["captured"].values()) + 1e-7:
            best = design
    return best


def optimize_network(nodes, routes, inlet_nodes, road_cells, ponds, runoff, config, *, capture_goal=None):
    if capture_goal is None or not inlet_nodes or not routes:
        return solve_network(nodes, routes, inlet_nodes, road_cells, ponds, runoff, config, capture_goal)

    paths = outlet_tree(nodes, routes, inlet_nodes, runoff, config)
    seed = None
    seed_seconds = min(7, config.solve_seconds * 0.45)
    if any(nodes[i].section >= 0 for i in paths):
        seed = seed_forest(nodes, routes, paths, runoff, config, seed_seconds)
    elif paths:
        seed_inlets = list(paths)[:6]
        seed_routes = [routes[i] for i in sorted(set().union(*(paths[i] for i in seed_inlets)))]
        _, seed, _ = solve_network(
            nodes, seed_routes, seed_inlets, road_cells, ponds, runoff, replace(config, solve_seconds=seed_seconds),
            capture_goal,
        )
    return solve_network(nodes, routes, inlet_nodes, road_cells, ponds, runoff,
                         replace(config, solve_seconds=config.solve_seconds - seed_seconds if paths else config.solve_seconds),
                         capture_goal, seed=seed)


def solve_network(nodes, routes, inlet_nodes, road_cells, ponds, runoff, config, capture_goal, *, seed=None):
    model = LinearModel()
    supply = float(runoff.local.sum()) * 1000  # L/s improves solver scaling.
    pipe_supply = min(supply, sum(min(config.intake, float(runoff.upstream[nodes[i].cell]) * 1000)
                                 for i in inlet_nodes))
    road_limit = config.max_road_flow
    road_events = [] if capture_goal is not None else road_cells[runoff.upstream[road_cells] * 1000 > road_limit]
    inlets = {nodes[node].cell: node for node in inlet_nodes}
    event_cells = sorted(set(road_events).union(inlets, *(cells for cells, _ in ponds)))
    downstream, lateral = runoff.events(event_cells)
    inbound = [[] for _ in event_cells]
    surface = {}
    road_set = set(road_events)
    for cell in event_cells:
        surface[cell] = model.var(min(supply, road_limit) if cell in road_set else supply)
    for cell, next_event in zip(event_cells, downstream):
        if next_event >= 0:
            inbound[next_event].append((surface[cell], -1))
    for cells, limit in ponds:
        model.row([(surface[cell], 1) for cell in cells], high=limit * 1000)

    # Use elevations relative to a local zero to keep big-M bounds tight.
    datum = min(n.ground for n in nodes)
    active, invert, balance = [], [], [[] for _ in nodes]
    structure_costs = {"inlet": config.inlet_cost, "junction": config.manhole_cost, "outlet": config.outlet_cost}
    minimum_outer = min(config.diameters) + 2 * config.wall
    for node in nodes:
        active.append(model.var(1, binary=True, cost=structure_costs[node.kind], simple=10))
        low = node.ground - config.max_depth - datum
        high = node.ground - config.cover - minimum_outer - datum
        if node.kind == "outlet" and node.invert is not None:
            low = high = node.invert - datum
        invert.append(model.var(high, low=low))
    capture = {}
    sections = {}
    minimum = min(0.001, capture_goal / 2) if capture_goal is not None else 0.001
    for index, cell in enumerate(event_cells):
        terms = [(surface[cell], 1), *inbound[index]]
        if cell in inlets:
            node = inlets[cell]
            intake = min(config.intake, supply)
            variable = model.var(intake)
            capture[node] = variable
            model.row([(variable, 1), (active[node], -intake)], high=0)
            section = nodes[node].section
            minimum_intake = minimum
            if section >= 0:
                sections.setdefault(section, []).append(node)
                minimum_intake = min(0.5, intake * 0.1, float(runoff.upstream[cell]) * 200)
            model.row([(variable, 1), (active[node], -max(minimum, minimum_intake))], low=0)
            terms.append((variable, 1))
            balance[node].append((variable, -1))
        model.row(terms, low=lateral[index] * 1000, high=lateral[index] * 1000)

    target = None
    covered = [model.var(1, binary=True) for _ in sections]
    for flag, candidates in zip(covered, sections.values()):
        model.row([(flag, 1), *((active[node], -1) for node in candidates)], high=0)
    if capture_goal is not None:
        if not capture or not routes or capture_goal <= 1e-5:
            return None, None, "infeasible"
        seed_capture = sum(seed["captured"].values()) * 1000 if seed else 0
        floor = minimum if covered else max(minimum, min(seed_capture, capture_goal) * 0.99999)
        target = model.var(capture_goal, low=floor)
        model.row([(target, 1), *((variable, -1) for variable in capture.values())], high=0)
        if covered and seed is not None:
            model.row([(flag, 1) for flag in covered], low=len(seed["served_sections"]))

    pipe_variables = []
    for route in routes:
        start, end, length = route.start, route.end, route.length
        up, down = invert[start], invert[end]
        drop = [(up, 1), (down, -1)]
        max_drop = model.hi[up] - model.lo[down]
        min_drop = model.lo[up] - model.hi[down]
        if max_drop < config.min_grade * length or min_drop > config.max_grade * length:
            continue
        flow = model.var(pipe_supply)
        balance[start].append((flow, 1))
        balance[end].append((flow, -1))
        choices = []
        placement = sum(routing_costs(route, config).values())
        for diameter in config.diameters:
            outer = diameter + 2 * config.wall
            width = outer + 0.6
            pipe_cost = length * config.pipe_cost * diameter / 0.3 - (
                pi * outer ** 2 / 4 * length * config.backfill_cost
            ) + placement
            use = model.var(1, binary=True, cost=pipe_cost, simple=length)
            choices.append((use, diameter))
            base = width * length * (route.mean_ground - datum + 0.15)
            half = width * length / 2
            upper = max(0, base - half * (model.lo[up] + model.lo[down]))
            lower = base - half * (model.hi[up] + model.hi[down])
            volume = model.var(upper, cost=config.excavation_cost + config.backfill_cost)
            model.row([(volume, 1), (use, -upper)], high=0)
            terms = [(volume, 1), (up, half), (down, half)]
            relax = max(0, -lower)
            model.row([*terms, (use, relax)], high=base + relax)
            model.row([*terms, (use, -upper)], low=base - upper)

            # The lower envelope of chords is a conservative piecewise-linear
            # capacity for the concave square-root term across the slope range.
            slopes = np.geomspace(config.min_grade, config.max_grade, 6)
            flows = [manning(diameter, grade, config.roughness) * 1000 for grade in slopes]
            for left, right, ql, qr in zip(slopes[:-1], slopes[1:], flows[:-1], flows[1:]):
                a = (qr - ql) / ((right - left) * length)
                b = ql - a * left * length
                relax = max(0, pipe_supply - a * min_drop - b)
                model.row([(flow, 1), (up, -a), (down, a), (use, relax)], high=b + relax)

        used = [(use, 1) for use, _ in choices]
        model.row([(flow, 1), *((use, -pipe_supply) for use, _ in choices)], high=0)
        model.row([(flow, 1), *((use, -minimum) for use, _ in choices)], low=0)
        for node in (start, end):
            model.row([*used, (active[node], -1)], high=0)
        lower_drop = config.min_grade * length
        upper_drop = config.max_grade * length
        relax = max(0, lower_drop - min_drop)
        model.row([*drop, *((use, -relax) for use, _ in choices)], low=lower_drop - relax)
        relax = max(0, max_drop - upper_drop)
        model.row([*drop, *((use, relax) for use, _ in choices)], high=upper_drop + relax)
        lower, upper = terrain_envelopes(route)
        for index in lower:
            f, ground = route.fraction[index], route.ground[index] - datum
            terms = [(up, 1 - f), (down, f)]
            cover = ground - config.cover
            max_z = (1 - f) * model.hi[up] + f * model.hi[down]
            relax = max(0, max_z - cover)
            model.row([*terms, *((use, relax + d + 2 * config.wall) for use, d in choices)], high=cover + relax)
        for index in upper:
            f, ground = route.fraction[index], route.ground[index] - datum
            terms = [(up, 1 - f), (down, f)]
            floor = ground - config.max_depth
            min_z = (1 - f) * model.lo[up] + f * model.lo[down]
            relax = max(0, floor - min_z)
            model.row([*terms, *((use, -relax) for use, _ in choices)], low=floor - relax)
        pipe_variables.append((route, flow, choices))

    for index, node in enumerate(nodes):
        if node.kind == "outlet":
            model.row(balance[index], low=-node.capacity * 1000, high=0)
        else:
            model.row(balance[index], low=0, high=0)
    def extract(result):
        if result.x is None:
            return None
        values = result.x
        structures = {}
        pipes = []
        breakdown = {key: 0.0 for key in ("inlet", "junction", "outlet", "pipe", "excavation", "backfill",
                                           "road_corridor", "offroad")}
        for route, flow, choices in pipe_variables:
            for use, diameter in choices:
                if values[use] <= 0.5:
                    continue
                for index in (route.start, route.end):
                    if index not in structures:
                        structures[index] = {**asdict(nodes[index]), "id": index, "invert": values[invert[index]] + datum}
                        breakdown[nodes[index].kind] += structure_costs[nodes[index].kind]
                z1, z2 = (structures[index]["invert"] for index in (route.start, route.end))
                grade = (z1 - z2) / route.length
                costs, excavation, backfill, material = quantities(route, diameter, z1, z2, config)
                for key, cost in costs.items():
                    breakdown[key] += cost
                depths = route.ground - (z1 + route.fraction * (z2 - z1))
                pipes.append({
                    "start": route.start, "end": route.end, "coordinates": route.coordinates,
                    "start_invert": z1, "end_invert": z2, "slope": grade,
                    "diameter": diameter, "length": route.length, "flow": values[flow] / 1000,
                    "offroad_length": min(route.offroad, route.length),
                    "capacity": manning(diameter, max(0, grade), config.roughness),
                    "min_cover": float(depths.min() - diameter - 2 * config.wall), "max_depth": float(depths.max()),
                    "excavation": excavation, "backfill": backfill, "material": material, "cost": sum(costs.values()),
                })
        captured = {node: values[var] / 1000 for node, var in capture.items() if node in structures}
        return {
            "nodes": list(structures.values()), "pipes": pipes, "captured": captured, "costs": breakdown,
            "served_sections": sorted({nodes[node].section for node in captured if nodes[node].section >= 0}),
            "cost": sum(breakdown.values()), "length": sum(pipe["length"] for pipe in pipes),
            "excavation": sum(pipe["excavation"] for pipe in pipes),
            "backfill": sum(pipe["backfill"] for pipe in pipes), "material": sum(pipe["material"] for pipe in pipes),
            "structure_count": len(structures),
            "gap": float(result.mip_gap) if getattr(result, "mip_gap", None) is not None else None,
        }

    if target is not None:
        # An extra served road section outweighs the entire flow term.
        # The cost pass then preserves coverage and captured runoff.
        first_objective = np.asarray(model.simple) * (1e-6 / max(1, sum(model.simple)))
        first_objective[covered] = -1
        first_objective[target] = -0.5 / capture_goal if covered else -1
        quick = model.solve(first_objective, config.solve_seconds * 0.65)
        initial = extract(quick)
        if quick.status == 2:
            return seed, seed, "feasible" if seed is not None else "infeasible"
        def collected_flow(design):
            return min(capture_goal, sum(design["captured"].values()) * 1000)

        def coverage_score(design):
            return len(design["served_sections"]), round(collected_flow(design), 3), -design["cost"]

        reference = max((design for design in (initial, seed) if design is not None), key=coverage_score, default=None)
        if reference is not None:
            if covered:
                model.row([(flag, 1) for flag in covered], low=len(reference["served_sections"]))
            capture_floor = collected_flow(reference) * 0.99999
            model.lo[target] = max(model.lo[target], capture_floor)
            model.row(enumerate(model.cost), high=reference["cost"] + 0.01)
        final = model.solve(model.cost, config.solve_seconds * 0.35)
        best = extract(final)
        # Retain an earlier layout when later stages time out or collect less.
        if reference is not None and (
            best is None or len(best["served_sections"]) < len(reference["served_sections"])
            or collected_flow(best) < capture_floor - 1e-5
        ):
            best = {**reference, "gap": None}
        status = "feasible" if best is not None else "infeasible" if final.status == 2 else "unresolved"
        return None, best, status

    quick = model.solve(model.simple, max(3, config.solve_seconds * 0.30))
    initial = extract(quick)
    if quick.status == 2:
        return initial, None, "infeasible"
    if initial is not None:
        model.row(enumerate(model.cost), high=initial["cost"] + 0.01)
    final = model.solve(model.cost, config.solve_seconds * 0.70)
    best = extract(final)
    if best is None or (initial and best["cost"] > initial["cost"] + 0.01):
        best = initial
        if best:
            best = {**best, "gap": None}
    status = "feasible" if best is not None else "infeasible" if final.status == 2 else "unresolved"
    return initial, best, status
