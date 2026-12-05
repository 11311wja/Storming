import sewer

class Node:

    def __init__(self, x: int = 0, y: int = 0, traversable: bool = True, type = sewer.SewerTile.NULL):
        self.tile = type
        self.x = x
        self.y = y
        self.traversable = traversable

        self.g_cost = 0
        self.h_cost = 0
        self.parent = None

    def __str__(self):
        return str(self.tile.value)

    def __repr__(self):
        return str(self.tile.value)

    def f_cost(self):
        return int(self.g_cost + self.h_cost * 1.1)