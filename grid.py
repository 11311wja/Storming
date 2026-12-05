import tile, pipe

class Grid:

    def __init__(self, width: int, height: int):

        self.terrain = [[tile.TileData for _ in range(width)] for _ in range(height)]