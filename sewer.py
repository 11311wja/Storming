from enum import Enum
from dataclasses import dataclass

class SewerTile(Enum):
    DRAIN = 0
    PIPE = 1

@dataclass
class PipeInfo():
    cost: int