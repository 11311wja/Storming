# Bronte Village test area

This 600 × 600 m sample covers central Bronte Village, including Lakeshore Road West, Bronte Road, and Marine Drive. All three layers use NAD83 / UTM zone 17N (EPSG:26917). The elevation raster has 1 m cells and covers easting 604399–604999 m and northing 4805244–4805844 m.

| File | Source and preparation |
| --- | --- |
| `roads.geojson` | 23 [Ontario Road Network](https://open.canada.ca/data/en/dataset/f61ce160-e432-4f4d-a06c-508b3da384f9) centreline features. Lines are clipped 7 m inside the elevation grid and pieces shorter than 3 m are omitted. The model uses assumed paved widths of 11 m for arterial roads, 8 m for collectors, and 7 m for other roads. |
| `houses.geojson` | 142 [Town of Oakville building footprints](https://www.arcgis.com/home/item.html?id=54b9be3206704ab4b3eee40ded45f4e0) fully inside the test area. They include residential and other buildings. |
| `dem.tif` | [Ontario's lidar-derived bare-earth elevation](https://data.ontario.ca/dataset/ontario-digital-terrain-model-lidar-derived), exported at 1 m resolution from the provincial elevation service. |

Choose **Bronte Village roads and buildings** under **Terrain files and examples** to load all three files together. You can also import them individually in the editor.

Contains information made available under the [Open Government Licence – Ontario](https://www.ontario.ca/page/open-government-licence-ontario) and the [Town of Oakville Open Data Licence](https://www.oakville.ca/town-hall/plans-strategies/open-data/open-data-licence/).
