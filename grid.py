import tile, sewer, node, random, shutil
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
        self.sewer = [[node.Node(x=x, y=y) for x in range(width)] for y in range(height)]

    def __str__(self):
        RED = '\033[91m'
        GREEN = '\033[92m'
        YELLOW = '\033[93m'
        RESET = '\033[0m'

        string = ""

        string += "-" * shutil.get_terminal_size().columns + "\nTERRAIN:\n"

        for row in range(len(self.terrain)):
            string += str(self.terrain[row]) + '\n'

        string += "-" * shutil.get_terminal_size().columns + "\nSEWER:\n"

        for row in range(len(self.sewer)):
            for col in range(len(self.sewer[row])):
                x = self.sewer[row][col]

                if x.tile == sewer.SewerTile.DRAIN:
                    string += RED + str(x.tile) + RESET

                elif x.tile == sewer.SewerTile.PIPE:
                    string += GREEN + str(x.tile) + RESET

                else:
                    string += str(x.tile)

                string += " "

            string += '\n'

        return string

    def get_neighbours(self, node: node.Node):
        neighbours = []

        for y in range(node.y - 1, node.y + 2):

            if y < 0 or y >= len(self.terrain):
                continue

            for x in range(node.x - 1, node.x + 2):

                if x < 0 or x >= len(self.terrain[0]):
                    continue

                if x == node.x and y == node.y:
                    continue

                neighbours.append(self.sewer[y][x])

        return neighbours

    def clear(self):

        for y in range(len(self.sewer)):

            for x in range(len(self.sewer[0])):

                if self.sewer[y][x].tile == sewer.SewerTile.NULL:
                    self.sewer[y][x].h_cost = 0
                    self.sewer[y][x].g_cost = 0