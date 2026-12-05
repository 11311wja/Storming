"""Command-line entry point for the road and terrain generation pipeline."""

import argparse
import json
from pathlib import Path

from rasterio.errors import RasterioError
from shapely.errors import ShapelyError

from .config import Config
from .export import save_map
from .housing import load_houses
from .pipeline import generate
from .road_geometry import load_roads
from .road_optimization import OptimizationError
from .terrain import Terrain


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fit 3D road surfaces on a GeoTIFF terrain grid.")
    parser.add_argument("--dem", required=True, type=Path, help="single-band elevation GeoTIFF")
    parser.add_argument("--roads", required=True, type=Path, help="road GeoJSON FeatureCollection")
    parser.add_argument("--houses", required=True, type=Path, help="housing GeoJSON FeatureCollection")
    parser.add_argument("--out", required=True, type=Path, help="directory for the terrain archive and reports")
    parser.add_argument("--config", type=Path, help="JSON file overriding engineering parameters")
    parser.add_argument("--vector-crs", help="CRS of GeoJSON files without a named CRS, e.g. EPSG:32613")
    parser.add_argument("--no-view", action="store_true", help="skip the interactive 3D HTML output")
    parser.add_argument("--explorer", action="store_true", help="export an offline 2D elevation and layout explorer")
    parser.add_argument("--map-label", default="Elevation and 2D site layout", help="subtitle in the 2D explorer")
    args = parser.parse_args(argv)

    try:
        output_paths = [args.out / name for name in ("terrain.npz", "report.json", "validation.html")]
        explorer_path = args.out / "explorer.html"
        inputs = {path.resolve() for path in (args.dem, args.roads, args.houses, args.config) if path}
        active_outputs = output_paths[:2] if args.no_view else output_paths
        if args.explorer:
            active_outputs = [*active_outputs, explorer_path]
        if inputs.intersection(path.resolve() for path in active_outputs):
            raise ValueError("An output path would overwrite an input file")
        config = Config.load(args.config) if args.config else Config()
        terrain = Terrain.load(args.dem)
        roads = load_roads(args.roads, terrain.grid.crs, config.station_spacing, args.vector_crs)
        houses = load_houses(args.houses, terrain, args.vector_crs)
        result = generate(terrain, roads, houses, config)
        args.out.mkdir(parents=True, exist_ok=True)
        save_map(output_paths[0], terrain, result.raster)
        output_paths[1].write_text(
            json.dumps(result.report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
        if not args.no_view:
            from .visualization import write_view

            write_view(output_paths[2], terrain, result.raster, roads, houses, result.profiles)
        if args.explorer:
            from .explorer import write_explorer

            write_explorer(
                explorer_path, terrain, roads, houses, args.dem, args.roads, args.houses,
                args.map_label, show_result=not args.no_view,
            )
    except OptimizationError as error:
        parser.exit(2, f"Optimization error: {error}\n")
    except (OSError, ValueError, RasterioError, ShapelyError) as error:
        parser.exit(2, f"Error: {error}\n")

    significant = len(result.report["road_edges"]["significant_jumps"])
    print(f"Exported {result.report['road_cells']:,} road cells and reported {significant:,} significant road-edge samples.")
    print(f"Outputs: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
