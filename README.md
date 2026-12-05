# Storming

Phase 1 fits smooth 3D road surfaces to an existing digital elevation model (DEM). It exports elevation and road classification on the original grid, preserves terrain outside the roads and under houses, and reports significant elevation differences along road edges.

## Run the demos

Use Python 3.11 or newer. Run these commands from the repository root in PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m storming.main --dem data/synthetic/dem.tif --roads data/synthetic/roads.geojson --houses data/synthetic/houses.geojson --out out/synthetic
.\.venv\Scripts\python.exe -m storming.main --dem data/real/dem.tif --roads data/real/roads.geojson --houses data/real/houses.geojson --out out/real
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

On macOS and Linux, use `.venv/bin/python` in those commands. The install also registers the `storming` command. Open either `out/*/validation.html` in a browser to rotate and zoom the original and modified terrain, inspect road cells and housing footprints, and compare original terrain samples with optimized centreline profiles. The HTML includes Plotly and works offline. Pass `--no-view` to produce only the archive and report.

Both datasets contain a centreline road, a polygon road, an at-grade crossing, and fixed housing footprints. The synthetic DEM is a 120 × 120, 1 m grid that can be regenerated with `python data/make_synthetic_dem.py`. The real DEM is a 64 × 64, 2 m USGS 3DEP export near Boulder, Colorado. The roads and houses on this DEM are illustrative. [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) · [GeoTIFF export request](https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage?bbox=475900,4427800,476028,4427928&bboxSR=32613&imageSR=32613&size=64,64&format=tiff&pixelType=F32&interpolation=RSP_BilinearInterpolation&f=image)

### Neighborhood map explorer

The neighborhood scenario places three hypothetical streets and eight housing footprints on the USGS tile. Run it to produce an interactive 2D input map alongside the Phase 1 results.

```powershell
.\.venv\Scripts\python.exe -m storming.main --dem data/real/dem.tif --roads data/neighborhood/roads.geojson --houses data/neighborhood/houses.geojson --out out/neighborhood --explorer --map-label "Boulder, Colorado · USGS 3DEP elevation and hypothetical layouts"
```

Open `out/neighborhood/explorer.html` directly in a browser. Use **Elevation** for the elevation colors and contours or **2D layout** for a clean view of the roads and housing footprints. The four layers can also be toggled individually. Drag to pan, use the wheel or map buttons to zoom, and hover over the map to read the original elevation and projected coordinates. The three input files download directly from the page. Keep `validation.html` alongside `explorer.html` to use **View 3D result**. The 2D explorer and its downloads work offline.

## Inputs

| Input | Format |
| --- | --- |
| Elevation | Single-band GeoTIFF, with projected horizontal metres and elevations in metres. Raster band scale and offset are applied. |
| Roads | GeoJSON FeatureCollection. A `LineString` or `MultiLineString` requires a positive full `width` property in metres. A `Polygon` or `MultiPolygon` supplies the footprint directly. |
| Housing | GeoJSON FeatureCollection of polygons or multipolygons. An empty `features` array is accepted. |

Declare the DEM's CRS in each GeoJSON with a named `crs` entry, as in the demo files, or use `--vector-crs EPSG:32613` to label untagged files whose coordinates are already in that CRS. Untagged GeoJSON defaults to EPSG:4326. The CLI checks CRS equality and uses all coordinates as supplied. Feature IDs are optional and must be unique within each input. A polygon may include a `properties.centerline` containing a GeoJSON `LineString` wholly inside its footprint. The inference method suits a single elongated corridor with one continuous transverse section per cut. Supply an explicit centreline or split complex or branching polygons.

## Outputs

| File | Contents |
| --- | --- |
| `terrain.npz` | Aligned `float64` elevation, `uint8` classification, and boolean validity arrays, plus JSON metadata with CRS WKT, six affine coefficients, pixel interpretation, units, and class labels. Code `0` maps to null and `1` maps to `road`. Invalid cells retain their source values and have code `0`. |
| `report.json` | Original and fitted station elevations, grades, interval curvatures, junction elevations, driveway endpoints and grades, houses without a connection, roads without eligible pixels, and sampled edge discontinuities. |
| `validation.html` | Interactive terrain and profile view. Large grids are downsampled for display. The archive retains the full grid. |

The archive is readable without pickle support.

```python
from pathlib import Path
from storming.export import load_map

terrain, classes, labels = load_map(Path("out/real/terrain.npz"))
row, col = 31, 32
x, y = terrain.grid.xy(row, col)
cell = {
    "x": float(x),
    "y": float(y),
    "elevation": float(terrain.elevation[row, col]) if terrain.valid[row, col] else None,
    "type": labels[int(classes[row, col])],
}
```

## Engineering model

1. **Plan geometry.** Buffer a supplied centreline by half its width with flat end caps, or retain its supplied polygon boundary. Infer a missing polygon axis from transverse midpoints along its longest oriented bounding-box axis. Place stations by arc length and include junction points. Sample the original DEM at station coordinates by bilinear interpolation using valid neighbours.
2. **Vertical profile.** For an interval of length $L_i$, optimize elevation $z_i$ and longitudinal grade $g_i=dz/ds$ at each station. Grade varies linearly across an interval, giving curvature $\kappa_i=(g_{i+1}-g_i)/L_i$ and the constraint $z_{i+1}-z_i=L_i(g_i+g_{i+1})/2$. The resulting quadratic segments meet with continuous elevation and grade. Bounds on station grade and interval curvature hold throughout each interval.
3. **Optimization.** OSQP minimizes $\sum_i w_i(z_i-h_i)^2+\lambda\sum_i L_i\kappa_i^2$ over the road network, where $h_i$ is the terrain sample and $w_i$ is half the length of each adjacent interval summed at station $i$. These weights account for unequal station spacing. Junctions constrain approach elevations to agree at a common crossing or at the closest centreline points of an identifiable endpoint connection. Coincident centreline segments and overlapping corridors without an identifiable at-grade connection are input errors.
4. **Houses and road surface.** The median valid cell elevation within each footprint fixes the housing reference. Subpixel footprints with no cell centres use the interpolated terrain at an interior point. The nearest eligible road is connected by its shortest straight segment to the house, within the configured distance and clear of other housing interiors. The difference between the fixed house elevation and the fitted road-edge elevation is bounded by driveway length times maximum driveway grade. Touching footprints require equal elevations at the contact point and housing takes priority for shared boundary cells. Positive-area road and housing overlaps are rejected.
5. **Cross slope and junctions.** Away from junctions, the crowned surface is the fitted profile at the projected station minus cross slope times lateral distance. Near-tied segment projections are blended in bends to keep the station continuous. At a junction, all approaches use one distance-weighted surface inside the shared footprint with a smooth transition to the individual crowns. Grade and curvature limits apply to longitudinal centreline profiles. Junction blending can produce steeper grades away from the centreline.
6. **Grid and diagnostics.** Rasterization replaces each valid road cell based on its centre. The original affine transform, extent, resolution, and validity mask are retained. Edge diagnostics compare the modelled road surface with the original DEM at the same location along exposed boundaries. Boundary samples are spaced by at most the shorter raster pixel dimension. Samples without a valid terrain value are counted, and reported discontinuities are left in place. A corridor narrower than the grid spacing can produce zero road cells.

The CLI reports infeasible bounds explicitly and exits with status 2 before creating output for that run. The report identifies houses that have no eligible driveway within the search distance.

## Configuration

Pass `--config parameters.json` to override any of these defaults. Grades are rise/run, so `0.10` means 10%.

| Key | Default | Meaning |
| --- | ---: | --- |
| `station_spacing` | 5.0 | Maximum distance between stations (m) |
| `smoothness` | 625.0 | Weight λ on integrated squared curvature (m⁴) |
| `max_road_grade` | 0.10 | Maximum absolute longitudinal grade |
| `max_vertical_curvature` | 0.015 | Maximum absolute change in grade per metre |
| `cross_slope` | 0.02 | Crown fall per metre from the centreline |
| `max_driveway_grade` | 0.15 | Maximum absolute straight driveway grade |
| `max_driveway_distance` | 50.0 | Maximum housing connection distance (m) |
| `junction_transition` | 5.0 | Blending distance beyond shared road footprints (m) |
| `edge_jump_threshold` | 0.50 | Absolute edge discontinuity to flag when exceeded (m) |

The tests exercise both DEMs through the CLI, archive round trips, station and surface continuity, driveway and crossing constraints, road and housing masks, preservation of NoData and rotated grids, and infeasible optimization.
