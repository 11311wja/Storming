import tile, sewer, random, shutil
from enum import Enum

def generate_random_grid(width: int, height: int):
    grid = Grid(width, height)

    for y in range(height):
        for x in range(width):

            grid.terrain[y][x] = tile.TileData(random.randint(0, 1000), tile.TileType.STREET, True)

    return grid

class Grid:

    def __init__(self, width: int, height: int):

        self.terrain = [[tile.TileData for _ in range(width)] for _ in range(height)]
        self.sewer = [[sewer.SewerTile.NULL for _ in range(width)] for _ in range(height)]

    def __str__(self):
        string = ""

        string += "-" * shutil.get_terminal_size().columns + "\nTERRAIN:\n"

        for row in range(len(self.terrain)):
            string += str(self.terrain[row]) + '\n'

        string += "-" * shutil.get_terminal_size().columns + "\nSEWER:\n"

        for row in range(len(self.sewer)):
            string += str(self.sewer[row]) + '\n'

        return string
