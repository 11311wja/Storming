import sewer, tile, grid, math

class Algorithm:

    @staticmethod
    def scoring_pass(grid: grid.Grid):
        ELEVATION_COST = 2

        costs = []

        for y in range(len(grid.terrain)):
            for x in range(len(grid.terrain[0])):
                costs.append(ELEVATION_COST * grid.terrain[y][x].elevation)

        costs.sort()

        return costs

    @staticmethod
    def drain_placing_pass(grid: grid.Grid, drains_to_place: int):
        pass
