from enum import Enum
from dataclasses import dataclass

class SewerTile(Enum):
    NULL = 0
    DRAIN = 1
    PIPE = 2

    def __str__(self):
        return str(self.value)

    def __repr__(self):
        return str(self.value)

@dataclass
class PipeInfo():
    cost: int