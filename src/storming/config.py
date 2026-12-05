"""Engineering parameters for Phase 1, using metres throughout."""

from dataclasses import dataclass, fields
import json
from math import isfinite
from pathlib import Path


@dataclass(frozen=True)
class Config:
    station_spacing: float = 5.0
    smoothness: float = 625.0
    max_road_grade: float = 0.10
    max_vertical_curvature: float = 0.015
    cross_slope: float = 0.02
    max_driveway_grade: float = 0.15
    max_driveway_distance: float = 50.0
    junction_transition: float = 5.0
    edge_jump_threshold: float = 0.50

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                raise ValueError(f"{field.name} must be a finite number")
            if value < 0 or (field.name in {"station_spacing", "junction_transition"} and value == 0):
                raise ValueError(f"Invalid value for {field.name}: {value}")

    @classmethod
    def from_values(cls, values: object) -> "Config":
        if not isinstance(values, dict):
            raise ValueError("Configuration must be a JSON object")
        unknown = values.keys() - {field.name for field in fields(cls)}
        if unknown:
            raise ValueError(f"Unknown configuration keys: {', '.join(sorted(unknown))}")
        return cls(**values)

    @classmethod
    def load(cls, path: Path) -> "Config":
        return cls.from_values(json.loads(path.read_text(encoding="utf-8")))
