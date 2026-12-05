"""Build an offline interactive Plotly HTML view for pipeline validation."""

from math import ceil, hypot
from pathlib import Path

import numpy as np
from plotly import graph_objects as go
from plotly.subplots import make_subplots
from shapely import get_parts

from .housing import House
from .rasterization import CellType, RasterizedTerrain
from .road_geometry import Road
from .road_optimization import Profile
from .terrain import Terrain


def write_view(
    path: Path, terrain: Terrain, result: RasterizedTerrain,
    roads: list[Road], houses: list[House], profiles: list[Profile],
) -> None:
    fig = make_subplots(
        rows=2, cols=2,
        specs=[[{"type": "scene"}, {"type": "scene"}], [{"colspan": 2}, None]],
        row_heights=[0.70, 0.30],
        subplot_titles=("Original terrain", "Modified terrain", "Centreline elevation profiles"),
    )
    height, width = terrain.grid.shape
    rows = np.linspace(0, height - 1, min(180, height), dtype=int)
    cols = np.linspace(0, width - 1, min(180, width), dtype=int)
    x, y = terrain.grid.xy(rows[:, None], cols[None, :])
    # An axis-aligned affine may return broadcastable grids on some Affine versions.
    x, y = np.broadcast_arrays(x, y)
    view = np.ix_(rows, cols)
    valid = terrain.valid[view]
    for col, elevation in enumerate([terrain.elevation, result.elevation], start=1):
        fig.add_trace(go.Surface(
            x=x, y=y, z=np.where(valid, elevation[view], np.nan),
            colorscale="Earth", showscale=False, name="Terrain",
            hovertemplate="Easting %{x:.2f} m<br>Northing %{y:.2f} m<br>Elevation %{z:.2f} m<extra></extra>",
        ), row=1, col=col)

    rr, cc = np.nonzero(result.classification == CellType.ROAD)
    stride = max(1, ceil(len(rr) / 35_000))
    rr, cc = rr[::stride], cc[::stride]
    road_x, road_y = terrain.grid.xy(rr, cc)
    fig.add_trace(go.Scatter3d(
        x=road_x, y=road_y, z=result.elevation[rr, cc],
        mode="markers", marker={"size": 3, "color": "#18355b"}, name="Road cells",
        hovertemplate="Easting %{x:.2f} m<br>Northing %{y:.2f} m<br>Elevation %{z:.2f} m<extra>Road</extra>",
    ), row=1, col=2)

    home_x, home_y, home_z, home_ids, home_reference = [], [], [], [], []
    affine = terrain.grid.transform
    pixel_spacing = min(hypot(affine.a, affine.d), hypot(affine.b, affine.e))
    sampled_elevations = terrain.elevation[view][valid]
    display_lift = max(0.05, 0.02 * float(np.ptp(sampled_elevations))) if len(sampled_elevations) else 0.05
    for house in houses:
        for polygon in get_parts(house.footprint):
            for ring in (polygon.exterior, *polygon.interiors):
                x, y = np.asarray(ring.segmentize(max(pixel_spacing, ring.length / 2000)).coords).T
                z = terrain.sample(x, y)
                z = np.where(np.isfinite(z), z, house.elevation) + display_lift
                home_x.extend([*x, None])
                home_y.extend([*y, None])
                home_z.extend([*z, None])
                home_ids.extend([house.id] * len(x) + [None])
                home_reference.extend([house.elevation] * len(x) + [None])
    for col in (1, 2):
        if houses:
            fig.add_trace(go.Scatter3d(
                x=home_x, y=home_y, z=home_z, text=home_ids, customdata=home_reference, mode="lines",
                line={"color": "#f28b22", "width": 7}, name="Housing footprints",
                legendgroup="housing", showlegend=col == 2,
                hovertemplate="%{text}<br>Reference elevation %{customdata:.2f} m<extra></extra>",
            ), row=1, col=col)

    palette = ("#225ea8", "#bb3e03", "#006d2c", "#7a5195", "#9c6500", "#007b83")
    for i, (road, profile) in enumerate(zip(roads, profiles)):
        color = palette[i % len(palette)]
        dense = np.linspace(profile.station[0], profile.station[-1], 8 * (len(profile.station) - 1) + 1)
        fig.add_trace(go.Scatter(
            x=profile.station, y=profile.original, name=f"{road.id} · terrain",
            line={"color": color, "dash": "dot"}, legendgroup=f"profile-{i}",
        ), row=2, col=1)
        fig.add_trace(go.Scatter(
            x=dense, y=profile.evaluate(dense), name=f"{road.id} · optimized",
            line={"color": color}, legendgroup=f"profile-{i}",
        ), row=2, col=1)

    axes = {"xaxis_title": "Easting (m)", "yaxis_title": "Northing (m)", "zaxis_title": "Elevation (m)",
            "aspectmode": "data"}
    fig.update_layout(
        template="plotly_white", title="Road and terrain validation", height=900,
        margin={"l": 45, "r": 30, "t": 95, "b": 45},
        scene=axes, scene2=axes, legend={"groupclick": "toggleitem"},
    )
    fig.update_xaxes(title_text="Distance along centreline (m)", row=2, col=1)
    fig.update_yaxes(title_text="Elevation (m)", row=2, col=1)
    fig.write_html(path, include_plotlyjs=True, auto_open=False)
