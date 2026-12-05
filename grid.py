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
        string = ""

        string += "-" * shutil.get_terminal_size().columns + "\nTERRAIN:\n"

        for row in range(len(self.terrain)):
            string += str(self.terrain[row]) + '\n'

        string += "-" * shutil.get_terminal_size().columns + "\nSEWER:\n"

        for row in range(len(self.sewer)):
            for col in range(len(self.sewer[row])):
                x = self.sewer[row][col]
                string += str(x.tile)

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