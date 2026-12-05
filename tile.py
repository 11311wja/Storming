from enum import Enum
from dataclasses import dataclass

class TileType(Enum):
    NULL = 0
    WATER = 1
    STREET = 2
    PROPERTY_DITCH = 3
    PROPERTY_NO_DITCH = 4


@dataclass()
class TileData:
    elevation: int = 0
    tile_type: TileType = TileType.NULL
    usable: bool = False

    def __str__(self):
        return str(self.elevation)

    def __repr__(self):
        return str(self.elevation)
