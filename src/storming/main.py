"""Command-line entry point for the road and terrain generation pipeline."""

import argparse
import json
from pathlib import Path

from rasterio.errors import RasterioError
from shapely.errors import ShapelyError

from .config import Config
from .file_pipeline import run_files
from .rasterization import AREA_TYPES
from .road_optimization import OptimizationError
from .spatial import LocalPlan
from .view_assets import plotly_asset_name


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fit 3D road surfaces on a GeoTIFF terrain grid.")
    parser.add_argument("--dem", required=True, type=Path, help="single-band elevation GeoTIFF")
    parser.add_argument("--roads", required=True, type=Path, help="road GeoJSON FeatureCollection")
    parser.add_argument("--houses", required=True, type=Path, help="housing GeoJSON FeatureCollection")
    parser.add_argument("--out", required=True, type=Path, help="directory for the terrain archive and reports")
    parser.add_argument("--config", type=Path, help="JSON file overriding engineering parameters")
    parser.add_argument("--vector-crs", help="CRS of GeoJSON files without a named CRS, e.g. EPSG:32613")
    parser.add_argument("--road-plan", type=Path, help="alignment JSON for untagged local road coordinates")
    parser.add_argument("--house-plan", type=Path, help="alignment JSON for untagged local housing coordinates")
    for cell in AREA_TYPES:
        layer = cell.name.lower()
        parser.add_argument(f"--{layer}", type=Path, help=f"{cell.name.title()} polygon GeoJSON")
        parser.add_argument(f"--{layer}-plan", type=Path, help=f"alignment JSON for local {layer} coordinates")
    parser.add_argument("--no-view", action="store_true", help="skip the interactive 3D HTML output")
    parser.add_argument("--explorer", action="store_true", help="export an offline 2D elevation and layout explorer")
    parser.add_argument("--map-label", default="Elevation and 2D site layout", help="subtitle in the 2D explorer")
    args = parser.parse_args(argv)

    try:
        outputs = ["terrain.npz", "report.json"]
        if not args.no_view:
            outputs.extend((
                "validation.html", "validation-data.js", "assets/validation.js", f"assets/{plotly_asset_name()}",
            ))
        if args.explorer:
            outputs.extend(("explorer.html", "explorer-data.js", "assets/explorer.css", "assets/explorer.js"))
        area_paths = {cell: getattr(args, cell.name.lower()) for cell in AREA_TYPES if getattr(args, cell.name.lower())}
        plan_files = {
            cell: getattr(args, f"{cell.name.lower()}_plan")
            for cell in area_paths if getattr(args, f"{cell.name.lower()}_plan")
        }
        inputs = {
            path.resolve() for path in (args.dem, args.roads, args.houses, args.config, args.road_plan, args.house_plan)
            if path
        }
        inputs.update(path.resolve() for path in (*area_paths.values(), *plan_files.values()))
        if inputs.intersection((args.out / name).resolve() for name in outputs):
            raise ValueError("An output path would overwrite an input file")
        config = Config.load(args.config) if args.config else Config()
        result = run_files(
            args.dem, args.roads, args.houses, args.out, config, vector_crs=args.vector_crs,
            view_3d=not args.no_view, map_label=args.map_label if args.explorer else None,
            road_plan=LocalPlan.parse(json.loads(args.road_plan.read_text(encoding="utf-8"))) if args.road_plan else None,
            house_plan=LocalPlan.parse(json.loads(args.house_plan.read_text(encoding="utf-8"))) if args.house_plan else None,
            area_paths=area_paths,
            area_plans={cell: LocalPlan.parse(json.loads(path.read_text(encoding="utf-8"))) for cell, path in plan_files.items()},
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
