# Storming

Phase 1 fits smooth 3D road surfaces to an existing digital elevation model (DEM). It exports elevation and road classification on a shared metric grid, preserves terrain outside the roads and under houses on that grid, and reports significant elevation differences along road edges.

## Run the demos

Use Python 3.11 or newer. Run these commands from the repository root in PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m storming.main --dem data/synthetic/dem.tif --roads data/synthetic/roads.geojson --houses data/synthetic/houses.geojson --out out/synthetic
.\.venv\Scripts\python.exe -m storming.main --dem data/real/dem.tif --roads data/real/roads.geojson --houses data/real/houses.geojson --out out/real
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

On macOS and Linux, use `.venv/bin/python` in those commands. The install also registers the `storming` command. Open either `out/*/validation.html` in a browser to rotate and zoom the original and modified terrain, inspect road cells and housing footprints, and compare original terrain samples with optimized centreline profiles. Keep the files in the output directory together so the view works offline. Pass `--no-view` to produce only the archive and report.

Both datasets contain a centreline road, a polygon road, an at-grade crossing, and fixed housing footprints. The synthetic DEM is a 120 × 120, 1 m grid that can be regenerated with `python data/make_synthetic_dem.py`. The real DEM is a 64 × 64, 2 m USGS 3DEP export near Boulder, Colorado. The roads and houses on this DEM are illustrative. [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) · [GeoTIFF export request](https://elevation.nationalmap.gov/arcgis/rest/services/3DEPElevation/ImageServer/exportImage?bbox=475900,4427800,476028,4427928&bboxSR=32613&imageSR=32613&size=64,64&format=tiff&pixelType=F32&interpolation=RSP_BilinearInterpolation&f=image)

### Neighborhood map explorer

The neighborhood scenario places three hypothetical streets and eight housing footprints on the USGS tile. Run it to produce an interactive 2D input map alongside the Phase 1 results.

```powershell
.\.venv\Scripts\python.exe -m storming.main --dem data/real/dem.tif --roads data/neighborhood/roads.geojson --houses data/neighborhood/houses.geojson --out out/neighborhood --explorer --map-label "Boulder, Colorado · USGS 3DEP elevation and hypothetical layouts"
```

Open `out/neighborhood/explorer.html` in a browser. Use **Elevation** for elevation colors and contours or **2D layout** for the roads and housing footprints. The four layers can also be toggled individually. Drag to pan, use the wheel or map buttons to zoom, and hover over the map to read the displayed elevation and projected coordinates. The download links point to the original source files. Keep the output files together and leave the input files at their original relative paths to use the explorer and downloads offline.

### Edit the inputs and rerun in a browser

Start the editor from the repository root. Leave this process running while you use the page.

```powershell
.\.venv\Scripts\python.exe -m storming.editor
```

Open [the local terrain workspace](http://127.0.0.1:8766/). Search an Ontario address, place name, or latitude and longitude. Selecting a match loads elevation for a 600 × 600 m site. Search uses the [Natural Resources Canada Geolocator](https://github.com/Canadian-Geospatial-Platform/GeoView-API-Geolocator). Elevation comes from the [Ontario LiDAR terrain dataset](https://data.ontario.ca/dataset/ontario-digital-terrain-model-lidar-derived) or the [Ontario Provincial DEM](https://data.ontario.ca/dataset/provincial-digital-elevation-model). The editor shows the source, grid spacing, and percentage of the site with elevation. It starts with empty roads and housing. **Try Oakville terrain** opens a bundled terrain-only sample.

The Ontario elevation map loads surrounding terrain as you pan and zoom. You can draw or edit roads anywhere Ontario elevation is available. The editor loads the terrain it needs for the road fit and selected drainage area. Imported GeoTIFFs supply coverage within the extent of the file.

Draw your route and choose **Finish road**. The dashboard fits road elevations automatically. **Edit road** lets you select a line and drag its corners, then updates the fit when you release. The map shows cut and fill and the results include maximum grade and flagged road edges. Open **3D comparison and elevation profiles** to inspect the existing and fitted surfaces and profiles. **Save run** exports the current design.

Importing your own terrain clears the example features while keeping any layers you imported or drew. To draw on the example terrain itself, choose **Remove example layers** under **Map layers**. You can run with a drawn road and add housing whenever you are ready.

Use **Draw house**, **Draw water**, or **Draw blocking** to draw an outline. With **Polygon** selected, click each corner and choose **Finish shape** or press Enter while the map has focus. Use **Undo point** to remove the last corner. For a rectangle, choose **Rectangle** and click two opposite corners. You can also import polygon GeoJSON. Water and Blocking appear in both result views and keep their terrain elevations. Blocking takes precedence where it overlaps Water. Move any road that overlaps a marked area before running. You can also generate a map with marked areas and no roads. The CLI accepts optional `--water` and `--blocking` GeoJSON inputs.

1. In **Site dimensions**, enter the width, height, and cell size in metres. For a searched site, **Apply dimensions** fetches a new tile at the site centre. Pan the map and choose **Load terrain around map centre** to move the coverage. For an uploaded file, **Resize elevation map** resamples the source about its centre. **Flat terrain** creates a site at one elevation. **Terrain files and examples** gives access to GeoTIFF and terrain JSON imports.
2. Import the road and housing GeoJSON files directly in **Map layers**, or edit the displayed map. **Draw road** adds a point per click and uses the displayed road width in metres. Choose **Finish road** to save the line. Road lines imported without a width use the current drawing width.
3. Select a layer in **Adjust a layer**. Change its scale with the slider or percentage field, or select **Move layer** and drag. **Fit layer to site** places an off-site or local-coordinate drawing within the map for manual adjustment. **Undo** reverses a recent layer edit.
4. Choose **Save run** to create a new 2D map, 3D result, report, and terrain archive. Each successful save records its inputs, alignment, and optimization choices under `out/editor`. Use **Edit inputs** in a generated 2D map to return to that run.

The editor leaves roads whose centrelines lie entirely outside the current terrain out of the calculation. The run report lists these roads and any buildings without valid elevation. Their shapes stay in the editable layers. A road that is only partly covered needs an elevation map that covers the whole road.

Use **Paste data or enter exact alignment** for a pasted elevation grid, pasted GeoJSON, or numeric positioning parameters.

### Storm drainage

1. Draw or import your roads. Choose **Select drainage area** above the map and draw a box around the section of road you want to simulate and the place where the water should end up.
2. Click the corners of a **receiving area** inside the drainage box and choose **Finish receiving area**. The app can use multiple outlets inside the polygon. It prioritizes connecting drains across road sections, then the volume of runoff collected, then pipe and excavation costs. Dashed marks identify sections with no connected drain in the current result. If the polygon crosses a drawn pond or stream, include its dry bank. Use **Change drainage area** or **Change receiving area** to try a different layout.
3. Open the drainage details to inspect the 3D layout, runoff layers and construction quantities. **Download results** packages a report, a WGS84 network GeoJSON with invert ordinates, and an NPZ with the classified elevation, flow directions, downstream cell indices, contributing area, catchments, runoff and depression layers. NPZ cells use the included CRS and affine transform. D8 directions 1–8 run clockwise from north and 0 denotes an outlet from the surface model or an inactive cell.

The route preview considers connections along roads and across open ground. **Pipe routing costs** has a separate per-metre routing charge for each, on top of pipe, excavation, and backfill costs. The pipe needs a steady fall between junctions and can run under rising ground within the cover and trench-depth limits. Flow arrows show the direction on the map. **Pipe elevations and slopes** lists the start, end, drop, and slope of each segment. The app estimates outlet depth and capacity unless you enter known values. Use a permitted discharge point with surveyed pipe-bottom elevation in the terrain's vertical datum and permitted flow in L/s for a site-specific design. The report records estimated inputs and indicates when surface runoff or ponding limits remain unmet.

**Bronte Village roads and buildings** in the examples menu loads a 600 × 600 m test area with matching road centrelines, building footprints, and elevation. The individual layers and their sources are in [the Bronte sample folder](data/bronte/README.md).

Drainage fits the roads through the selected region and uses the original housing footprints. It fetches additional Ontario elevation from the same source when needed. The road fit can use a short margin around the box. Rainfall, surface flow and pipe routing are limited to the box itself. Point drainage uses weighted Rational Method peak runoff with a uniform storm. Priority-flood routing assigns D8 receivers across flats and reports each depression's spill depth and storage. The estimated volumes use a constant-duration storm. Open edges are exits from the surface study and pipe discharge uses the chosen destination. Buildings block surface flow and each roof cell drains to the nearest available terrain cell with a runoff coefficient of 1. Select the full contributing area if you want its runoff represented. See the [Priority-Flood paper](https://doi.org/10.1016/j.cageo.2013.04.024) and [FHWA Urban Drainage Design Manual](https://www.fhwa.dot.gov/engineering/hydraulics/library_arc.cfm?id=189&pub_number=22).

The mixed-integer model jointly selects inlet capture, pipe corridors, commercial diameters, inverts, and shared junctions. It uses a conservative piecewise-linear bound for full-flow Manning capacity and checks the final result against the original equation. It checks slope, depth, and clearance using sampled ground along each pipe. Pipe corridors avoid housing, water, and blocking polygons. Excavation uses the full route profile with 0.3 m side clearance and 0.15 m bedding. Pipe price scales with diameter from the entered 300 mm rate, and unit costs are illustrative CAD defaults. Results are bounded by the candidate network and solve time. Hydraulic estimates use peak flow with simplified storage and uniform-flow sizing. Tailwater, time-varying runoff, underground utilities, detailed inlet hydraulics, and municipal approvals are outside this preliminary model. [SciPy mixed-integer solver](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.milp.html)

### Terrain JSON

Terrain JSON contains a geographic or projected CRS, six Rasterio affine coefficients, and a rectangular array of elevations. The first row is raster row zero. Use `null` for missing cells. Elevations default to metres. Set `"elevationUnit": "ft"` or `"elevationUnit": "us-ft"` when appropriate.

```json
{
  "crs": "EPSG:32613",
  "transform": [2, 0, 475900, 0, -2, 4427928],
  "elevation": [
    [1712.4, 1712.6, 1712.8],
    [1712.9, 1713.1, null]
  ]
}
```

The editor accepts single-band GeoTIFFs up to 1 GiB. The on-screen preview is reduced for display. The model uses the working grid at its original resolution up to 32 million cells. For larger grids, the editor suggests a cell size in **Site dimensions** that you can apply before running. Pasted terrain JSON supports up to one million cells. The service listens on this computer only. Pass `--port` or `--out` to change the port or saved-run folder.

### Oakville real-data example

The bundled Oakville example uses a 540 × 540 m lidar-derived terrain tile at 1 m resolution, 15 road features, and 304 building footprints. All three files are in NAD83 / UTM zone 17N. See [the Oakville sources and preparation notes](data/oakville/README.md).

### Align different map scales

Terrain cells have a ground size defined by the affine transform. The solver converts georeferenced vectors to the terrain's metric working CRS, so vector coordinates can be in degrees or feet and the terrain can have a different cell size. For already projected metric terrain the source grid is kept, except Web Mercator. Geographic, foot-based, and Web Mercator elevation grids are resampled to the site's UTM zone with bilinear interpolation. Elevation units are converted separately, and the raw inputs remain available. The report includes the source terrain CRS, working CRS, working cell dimensions, and local drawing settings.

Under **Paste data or enter exact alignment**, choose **Local drawing units** separately for roads or housing when that layer has arbitrary drawing coordinates. Enter metres per drawing unit, a drawing anchor, and the easting and northing of the same point in the **working** projected CRS. Rotation is counterclockwise from projected east. Enable the Y-axis switch for drawings whose Y increases down. The road width switch determines whether a centreline width is in drawing units or already in metres.

For the Oakville drawing example, the terrain has 1 m cells, while a drawing segment from `(0, 0)` to `(5, 0)` is 50 m long. The drawing origin maps to easting `603700` and northing `4806100` in EPSG:26917. For CLI use, pass the same parameters as a JSON file to `--road-plan` or `--house-plan`.

```json
{"metres_per_unit": 10, "x": 0, "y": 0, "easting": 603700, "northing": 4806100}
```

An unreferenced drawing needs a known scale and anchor. Matching the apparent sizes of the map extents is insufficient to place it on the terrain.

### Tune road optimization

In **Optimization settings**, change global smoothing, grade and curvature limits, station spacing, cross slope, driveway limits, or edge diagnostics. Under **Road profiles**, **More smoothing** applies ten times the global smoothing weight to that road. **Straight grade** enforces zero change in longitudinal grade along that road, allowing a constant uphill or downhill slope. These options keep the horizontal route from the input map. A straight grade can conflict with driveway or junction constraints and the solver reports infeasibility so the setting can be revised. For the CLI, set a feature's `properties.profile` to `smoother` or `straight`.

## Inputs

| Input | Format |
| --- | --- |
| Elevation | Single-band GeoTIFF with an affine transform and a geographic or projected CRS. Raster band scale and offset are applied. The editor also accepts elevation-grid JSON. |
| Roads | GeoJSON FeatureCollection. A `LineString` or `MultiLineString` requires a positive full `width` property in metres. A `Polygon` or `MultiPolygon` supplies the footprint directly. |
| Housing | GeoJSON FeatureCollection of polygons or multipolygons. An empty `features` array is accepted. |

For georeferenced GeoJSON, declare its source CRS in a named `crs` entry or use `--vector-crs` to label untagged files. Untagged georeferenced GeoJSON defaults to EPSG:4326. Road widths in georeferenced GeoJSON are in metres. For arbitrary local coordinates, supply a drawing alignment and omit the named CRS. Feature IDs are optional and must be unique within each input. A polygon may include a `properties.centerline` containing a GeoJSON `LineString` wholly inside its footprint. The inference method suits a single elongated corridor with one continuous transverse section per cut. Supply an explicit centreline or split complex or branching polygons.

## Outputs

| File | Contents |
| --- | --- |
| `terrain.npz` | Aligned `float64` elevation, `uint8` classification, and boolean validity arrays, plus JSON metadata with CRS WKT, six affine coefficients, pixel interpretation, units, and class labels. Codes are `0` for unclassified, `1` for road, `2` for water, and `3` for blocking. Invalid cells retain their source values and have code `0`. |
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
6. **Grid and diagnostics.** Rasterization replaces each valid road cell based on its centre. The working grid's affine transform, extent, resolution, and validity mask are retained. Edge diagnostics compare the modelled road surface with the working DEM at the same location along exposed boundaries. Boundary samples are spaced by at most the shorter raster pixel dimension. Samples without a valid terrain value are counted, and reported discontinuities are left in place. A corridor narrower than the grid spacing can produce zero road cells.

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
