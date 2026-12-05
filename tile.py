from enum import Enum
from dataclasses import dataclass

class TileType(Enum):
    WATER = 0
    STREET = 1
    PROPERTY_DITCH = 2
    PROPERTY_NO_DITCH = 3


@dataclass()
class TileData:
    height: int
    tile_type: TileType
    usable: bool
