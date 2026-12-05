"""Build an offline interactive Plotly HTML view for pipeline validation."""

from html import escape
from importlib.resources import files
from math import ceil
from pathlib import Path
from string import Template

import numpy as np
from plotly import graph_objects as go
from plotly.offline import get_plotlyjs
from plotly.subplots import make_subplots
from shapely import get_parts

from .housing import House
from .rasterization import CellType, RasterizedTerrain
from .road_geometry import Road
from .road_optimization import Profile
from .terrain import Terrain
from .view_assets import file_href, plotly_asset_name, web_asset, write_asset


def _display_cells(classification: np.ndarray, cell: CellType, limit: int) -> tuple[np.ndarray, np.ndarray]:
    cells = classification.ravel()
    block_size = 256 * 1024
    starts = range(0, cells.size, block_size)
    count = sum(np.count_nonzero(cells[start:start + block_size] == cell) for start in starts)
    stride = max(1, ceil(count / limit))
    kept = []
    found = 0
    for start in starts:
        matches = np.flatnonzero(cells[start:start + block_size] == cell)
        kept.append(start + matches[(-found) % stride::stride])
        found += matches.size
    return np.divmod(np.concatenate(kept), classification.shape[1])


def build_view(
    terrain: Terrain, result: RasterizedTerrain,
    roads: list[Road], houses: list[House], profiles: list[Profile],
    *, preview: bool = False,
) -> go.Figure:
    fig = make_subplots(
        rows=2, cols=2,
        specs=[[{"type": "scene"}, {"type": "scene"}], [{"colspan": 2}, None]],
        row_heights=[0.70, 0.30],
        subplot_titles=("Original terrain", "Modified terrain", "Centreline elevation profiles"),
    ) if profiles else make_subplots(
        rows=1, cols=2, specs=[[{"type": "scene"}, {"type": "scene"}]],
        subplot_titles=("Original terrain", "Classified terrain"),
    )
    grid = terrain.grid
    height, width = grid.shape
    side = 100 if preview else 180
    rows = np.linspace(0, height - 1, min(side, height), dtype=int)
    cols = np.linspace(0, width - 1, min(side, width), dtype=int)
    if grid.transform.b == 0 and grid.transform.d == 0:
        x, y = grid.xy(0, cols)[0], grid.xy(rows, 0)[1]
    else:
        x, y = np.broadcast_arrays(*grid.xy(rows[:, None], cols[None, :]))
    surface_x, surface_y = x.round(3).tolist(), y.round(3).tolist()
    view = np.ix_(rows, cols)
    valid = terrain.valid[view]
    surfaces = [np.where(valid, elevation[view], np.nan) for elevation in (terrain.elevation, result.elevation)]
    height_range = None
    if valid.any():
        low, high = min(float(np.nanmin(z)) for z in surfaces), max(float(np.nanmax(z)) for z in surfaces)
        padding = max(0.1, (high - low) * 0.05)
        height_range = [low - padding, high + padding]
    for col, elevation in enumerate(surfaces, start=1):
        fig.add_trace(go.Surface(
            x=surface_x, y=surface_y, z=elevation.round(3).tolist(),
            colorscale="Earth", showscale=False,
            cmin=height_range[0] if height_range else None, cmax=height_range[1] if height_range else None,
            name="Unclassified terrain" if col == 2 else "Original terrain", showlegend=col == 2,
            hovertemplate="Easting %{x:.2f} m<br>Northing %{y:.2f} m<br>Elevation %{z:.2f} m<extra></extra>",
        ), row=1, col=col)

    for cell, label, color in (
        (CellType.ROAD, "Road", "#18355b"), (CellType.WATER, "Water", "#278bc1"), (CellType.BLOCKING, "Blocking", "#9c56b7"),
    ):
        rr, cc = _display_cells(result.classification, cell, 9_000 if preview else 35_000)
        if not len(rr):
            continue
        display_x, display_y = grid.xy(rr, cc)
        marker = {"size": 3, "color": color}
        changes = None
        hover = "Easting %{x:.2f} m<br>Northing %{y:.2f} m<br>Elevation %{z:.2f} m"
        if preview and cell == CellType.ROAD:
            changes = (result.elevation[rr, cc] - terrain.elevation[rr, cc]).round(3).tolist()
            spread = max(0.05, max(abs(delta) for delta in changes))
            marker.update(
                color=changes, cmin=-spread, cmax=spread,
                colorscale=[[0, "#b45330"], [0.5, "#cdd9df"], [1, "#2563a2"]],
            )
            hover += "<br>Change %{customdata:+.2f} m"
        fig.add_trace(go.Scatter3d(
            x=display_x.round(3).tolist(), y=display_y.round(3).tolist(), z=result.elevation[rr, cc].round(3).tolist(),
            mode="markers", marker=marker, name=label, customdata=changes,
            hovertemplate=hover + f"<extra>{label}</extra>",
        ), row=1, col=2)

    home_x, home_y, home_z, home_ids, home_reference = [], [], [], [], []
    pixel_spacing = min(grid.for_display(side).cell_size)
    sampled_elevations = terrain.elevation[view][valid]
    display_lift = max(0.05, 0.02 * float(np.ptp(sampled_elevations))) if len(sampled_elevations) else 0.05
    for house in houses:
        for polygon in get_parts(house.footprint):
            for ring in (polygon.exterior, *polygon.interiors):
                x, y = np.asarray(ring.segmentize(max(pixel_spacing, ring.length / 2000)).coords).T
                z = terrain.sample(x, y)
                z = np.where(np.isfinite(z), z, house.elevation) + display_lift
                home_x.extend(x.round(3).tolist() + [None])
                home_y.extend(y.round(3).tolist() + [None])
                home_z.extend(z.round(3).tolist() + [None])
                home_ids.extend([escape(house.id)] * len(x) + [None])
                home_reference.extend([round(house.elevation, 3)] * len(x) + [None])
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
        name = escape(road.id)
        stations = len(profile.station)
        selected = np.linspace(0, stations - 1, min(512 if preview else 2048, stations), dtype=int)
        dense = np.linspace(profile.station[0], profile.station[-1], min(1024 if preview else 4096, 8 * (stations - 1) + 1))
        fig.add_trace(go.Scatter(
            x=profile.station[selected].round(3).tolist(), y=profile.original[selected].round(3).tolist(),
            name=f"{name} · terrain",
            line={"color": color, "dash": "dot"}, legendgroup=f"profile-{i}",
        ), row=2, col=1)
        fig.add_trace(go.Scatter(
            x=dense.round(3).tolist(), y=profile.evaluate(dense).round(3).tolist(), name=f"{name} · optimized",
            line={"color": color}, legendgroup=f"profile-{i}",
        ), row=2, col=1)

    axes = {"xaxis_title": "Easting (m)", "yaxis_title": "Northing (m)",
            "zaxis": {"title": "Elevation (m)", "range": height_range}, "aspectmode": "data"}
    fig.update_layout(
        template="plotly_white", title=None if preview else "Road and terrain results", height=640 if preview else 900,
        margin={"l": 48, "r": 20, "t": 30 if preview else 95, "b": 45},
        scene=axes, scene2=axes, legend={"groupclick": "toggleitem"},
        uirevision=str((grid.crs.to_string(), grid.bounds)) if preview else None,
    )
    if profiles:
        fig.update_xaxes(title_text="Distance along centreline (m)", row=2, col=1)
        fig.update_yaxes(title_text="Elevation (m)", row=2, col=1)
    return fig


def write_view(
    path: Path, terrain: Terrain, result: RasterizedTerrain,
    roads: list[Road], houses: list[House], profiles: list[Profile],
    *, asset_dir: Path | None = None,
) -> None:
    data = build_view(terrain, result, roads, houses, profiles).to_json()
    path.with_name("validation-data.js").write_text(f"window.stormingValidationData = {data};\n", encoding="utf-8")
    asset_dir = asset_dir if asset_dir is not None else path.parent / "assets"
    javascript = web_asset(asset_dir, "validation.js")
    plotly = asset_dir / plotly_asset_name()
    if not plotly.is_file():
        write_asset(plotly, get_plotlyjs().encode("utf-8"))
    template = Template(files("storming").joinpath("web", "validation.html").read_text(encoding="utf-8"))
    path.write_text(
        template.substitute(plotly=file_href(plotly, path), javascript=file_href(javascript, path)),
        encoding="utf-8",
    )
