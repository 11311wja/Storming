import sewer, tile, node, grid, math, pathfinding
from collections import deque
from dataclasses import dataclass

@dataclass
class ScoreInfo:
    x: int = 0
    y: int = 0
    cost: int = 0

class Algorithm:

    @staticmethod
    def scoring_pass(grid: grid.Grid):
        ELEVATION_COST = 2

        costs = []

        for y in range(len(grid.terrain)):
            for x in range(len(grid.terrain[0])):

                if (grid.terrain[y][x].tile_type == tile.TileType.NULL):
                    continue

                if (not grid.terrain[y][x].usable):
                    continue

                costs.append(ScoreInfo(x, y, ELEVATION_COST * grid.terrain[y][x].elevation))

        costs.sort(key=lambda x: x.cost)

        return costs

    @staticmethod
    def drain_placing_pass(grid: grid.Grid, lowest_costs: list[ScoreInfo], drains_to_place: int):
        drains = []

        cost_queue = deque(lowest_costs)
        for _ in range(drains_to_place):
            cost_info = cost_queue.popleft()

            drains.append(node.Node(cost_info.y, cost_info.x, False, sewer.SewerTile.DRAIN))
            grid.sewer[cost_info.y][cost_info.x] = drains[len(drains) - 1]

        return drains

    @staticmethod
    def connect_drains(grid: grid.Grid, drains: list[node.Node]):
        for first in range(len(drains) - 1):
            for second in range(first + 1, len(drains) - 1):
                path: list[node.Node] = pathfinding.AStar.find_path(grid, drains[first], drains[second])

                for node in path:
                    print("TRACE")
                    grid.sewer[node.y][node.x].tile = sewer.SewerTile.PIPE


terrain = grid.generate_random_grid(25, 25)
drains = Algorithm.drain_placing_pass(terrain, Algorithm.scoring_pass(terrain), 5)
Algorithm.connect_drains(terrain, drains)
# print(terrain)