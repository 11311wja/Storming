import tile, sewer
from enum import Enum

class Grid:

    def __init__(self, width: int, height: int):

        self.terrain = [[tile.TileData for _ in range(width)] for _ in range(height)]
        # self.costs = [[0 for _ in range(width)] for _ in range(height)]
        self.sewer = []