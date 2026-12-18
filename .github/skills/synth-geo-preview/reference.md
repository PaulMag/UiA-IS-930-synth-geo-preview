# Scene spec and generator reference

Source of truth: `src/synth_geo_preview/generate.py` (`Ctx`, `entity`, `DERIVES`, `ATTR_TYPES`,
`MEASURES`, `check_spec`, `build`). If this file and the code disagree, the code wins.

## Generator functions (`out/<contract-id>/generator.py`)

`tables.<name>.generator` names a function in `generator.py`. The toolkit calls it once per table with a `ctx` and
expects a list of records made with `entity(...)`. The number of records is the table's record count (1-100).

```python
from synth_geo_preview.generate import entity, point, poly

def observations(ctx):
    return [entity({"main": point(x, y)}, species="...") for x, y in ...]
```

- `entity(geoms=None, **fields)`: `geoms` maps a key to a shapely geometry in the local frame; `"main"` is the
  default key used by `{from: entity}`. Fields are values the spec can read with `entity_field`.
- Coordinates are in a local metric frame centred on `scene.center` (x = east, y = north, metres). Every vertex must
  lie within `[-ctx.half, ctx.half]` on both axes. Give 3D geometries real Z values (metres) when the contract has
  `dimensions: 3`; 2D geometries are lifted to Z = 0 otherwise.
- The toolkit promotes Point/LineString/Polygon to the Multi type when needed, densifies `geography` columns
  (`scene.geography_max_segment_m`, default 1000) and projects into each column's CRS.

`ctx` attributes:

| Attribute | Meaning |
|---|---|
| `ctx.rng` | `random.Random` seeded from `seed` and the table name; the only source of randomness to use |
| `ctx.scene` | `extent`, `half`, `lon`, `lat`; `to_local(lon, lat)` -> (x, y); `ct_to(crs)` / `ct_from(crs)`: pyproj transformers between the local frame and a CRS |
| `ctx.half` | half the window side in metres |
| `ctx.params` | the table's `params` from the spec (`{}` if none) |
| `ctx.table` | the table name |
| `ctx.crs` | CRS of the table's first `from: entity` geometry column (`None` for tables without geometry) |

Imports from the toolkit are limited to `entity`, `point(x, y)` and `poly(coords)` from
`synth_geo_preview.generate`. Do not import its other functions: build the geometry with `shapely`, `numpy` (seeded
from `ctx.rng`), `pyproj`, `math` and the rest of the standard library, written for this contract. Useful shapely
building blocks include `voronoi_polygons`, `buffer`, `intersection`/`difference`, `unary_union`,
`affinity.rotate`/`scale`, `segmentize` and `transform`; which ones fit depends on the data. Put the reasoning for
the layout in a short docstring.

If the contract needs something the toolkit cannot write or check (for example a geometry type it does not
support), say so; do not fake it with the wrong geometry type.

## Geometry rules (`tables.<name>.geometry.<column>`)

Every geometry/geography column in the contract needs one rule.

- `{from: entity}`: the function's `"main"` geometry. `{from: entity, geom: <key>}`: another key from `entity(...)`,
  for tables with several independently generated geometry columns.
- `{derive: <name>, of: <other geometry column>}`: computed from another (entity-sourced) column of the same record.

| `derive` | Result | Notes |
|---|---|---|
| `centroid` | Point | may fall outside concave polygons |
| `point_on_surface` | Point | always inside the polygon, near its middle; for label points, not for real places such as capitals |
| `start_point` | Point | first vertex of a line column |
| `end_point` | Point | last vertex of a line column |

Derived geometries are Points only, so they only fit columns with `subType: Point`.

## Attribute rules (`tables.<name>.attributes.<column>`)

One rule for every non-geometry column: `{type: <type>, ...}`. Any rule may add `null_prob: 0.1` (probability of
null), but **never on `required` columns**. Columns without a rule get a generic default and a warning.

| `type` | Parameters | Example |
|---|---|---|
| `constant` | `value` | `{type: constant, value: Amersfoort}` |
| `choice` | `values`, optional `weights` | `{type: choice, values: [A, B], weights: [3, 1]}` |
| `from_list` | `values`: used in order, wrapping around | names of counties/municipalities, capitals; list as long as the records for unique values |
| `pattern` | `pattern` (Python format string), `start` (1), `step` (1) | `{type: pattern, pattern: "KNR-{seq:05d}", start: 4107, step: 7}`; may use `{seq}`, `{i}` (record index), entity fields and earlier columns of the same table |
| `int_range` | `range: [lo, hi]` | founding year: `[1700, 1990]` |
| `float_range` | `range: [lo, hi]`, `decimals` (2) | |
| `date_range` | `range: ["2026-01-01", "2026-12-31"]` | use for `date` and `timestamp` columns |
| `boolean` | `p` (0.5) | |
| `random_string` | `length` (6), `alphabet` | |
| `entity_field` | `field`: a field returned by the generator function | `{type: entity_field, field: species}`: use it for values that depend on the generated layout |
| `geometry_measure` | `of`: an entity-sourced geometry column; `measure`: `area` or `length`; `unit`: `m2`, `ha`, `km2` (area) or `m`, `km` (length); `decimals` (3) | `{type: geometry_measure, of: boundary, measure: area, unit: km2}`: use it for any column that is an area or length of the geometry, so the value matches the drawn shape |
| `lookup_within` | `table`, `geometry`, `of`, `field` | copies `field` from the record of an **earlier** table whose `geometry` polygon contains this record's point `of` |

Tables may optionally configure colouring with `render: {color_by: <column>, palette: <matplotlib colormap>}`.
Numeric columns colour polygon layers with a colour map (default `YlOrRd`; use a sequential palette for counts and
densities). String or boolean columns colour point layers categorically; choose a discrete palette such as `tab10`
or `Set1`. Both the PNG and the catalog map use the same colours, the map legend shows the category values, and
feature attributes remain available in hover tooltips.

Tips for plausible data:
- Derive values from the contract's descriptions: units, domains, enumerations, formats (IDs, codes, dates).
- Values tied to the layout (class per cluster, count per cell, parent area code, track kind) are computed in the
  generator and read with `entity_field`, so they agree with the geometry.
- Names that belong together (county and its capital) go in `from_list` lists in the same order, so row *n* of
  both columns refer to each other.
- Keep related columns consistent. Use `geometry_measure` for areas and lengths, `lookup_within` for values
  that must agree with another table's polygons.
- Tables in `spec.tables` must be ordered so that tables referenced by `lookup_within` come first.

## Statistics file

Optional: `stats/<contract-id>.yaml`, provided by the data owner next to the contract. It holds aggregate
statistics computed from the real data, never individual records or coordinates: every value describes at least
`min_group_size` features. Quantiles are written as `{p10: ..., p50: ..., p90: ...}` (any subset of p01-p99, `min`,
`max`); histograms as `{bin: share}` with shares summing to 1. Example:
[stats/n50-arealdekke.yaml](../../../stats/n50-arealdekke.yaml).

```yaml
stats_version: 1
contract: <contract-id>
min_group_size: 10
tables:
  <table name>:
    record_count: ...
    attributes: {<column>: {...}}
    geometry: {<column>: {...}}
```

Suggested statistics. Not every key has to be present; use what is there.

**Every attribute** (`attributes.<column>`): `null_fraction`, `distinct_fraction` or `distinct_count`, plus by
logical type:

| Type | Statistics |
|---|---|
| integer, number | `range`, quantiles, `histogram` |
| string | `top_values` (share per value), `length` quantiles, `pattern` (for example `"^[0-9]{3}$"`) |
| date, timestamp | `range`, `by_year` or `by_month` |
| boolean | `true_fraction` |

**Every geometry column** (`geometry.<column>`): `geometry_type`, `crs`, `null_fraction`, `invalid_fraction`,
`bbox_wgs84`, `parts_per_feature` (Multi types), and `distribution`: `share_by_region`, `clustering` (method and
parameters), `cluster_count`, `noise_fraction`, `features_per_cluster`, `cluster_extent_m`.

| Geometry | Size and shape | Relations and layout |
|---|---|---|
| Point | `z_m` (3D) | `nearest_neighbour_m`, `clark_evans_ratio` (< 1 clustered, 1 random, > 1 regular), `duplicate_fraction`, `inside_layer` (share inside another layer's polygons) |
| LineString | `length_m`, `vertex_count`, `segment_length_m`, `sinuosity` (length / start-end distance), `bearing_deg` histogram, `closed_fraction`; 3D: `z_m`, `gradient` | `endpoint_degree` (share of ends that are dangling, or meet 2, 3+ lines), `self_intersection_fraction`, `crossing_fraction` |
| Polygon | `area_m2`, `perimeter_m`, `vertex_count`, `compactness` (4π·area/perimeter²), `elongation` (long/short side of minimum rotated rectangle), `axis_orientation_deg` histogram (long axis, 0-180 from north); edges: `convexity` (area / convex hull area), `hull_perimeter_ratio` (perimeter / convex hull perimeter), `fractal_dimension` (outer ring, 1 = smooth, higher = more jagged), `turning_angle_deg` (median absolute turn per vertex), `segment_length_m` (median vertex spacing); structure: `mean_width_m` (2·area/perimeter, the width of a strip), `max_width_m` (widest point, largest inscribed circle), `erosion_area_share` (share of area left after shrinking inwards by each distance in metres), `bays_per_feature` (pockets between the outline and its convex hull); centreline (raster skeleton, branches split at junctions): `centerline_length_m`, `endpoints_per_feature`, `junctions_per_feature`, `single_run_fraction` (2 ends, no junctions: one strip), `branch_length_m`, `local_width_m` (median width per branch), `branch_aspect` (branch length / width), `centerline_sinuosity` (branch length / end-to-end distance), `width_cv` (variation of width along the centreline), `neck_ratio` (share of `max_width_m` at which shrinking inwards first splits the feature into two sizeable parts; 1 = never); holes: `holes_fraction`, `holes_per_holed_feature`, `hole_area_m2`, `hole_area_share` (hole area / outer ring area, features with holes), `hole_elongation` | `overlap_fraction`, `touching_fraction`, `neighbours_per_feature`, `nearest_neighbour_m` (boundary to boundary), `coverage` (share of the area covered; 1 = gap-free tiling), `inside_layer` |

Using statistics:
- Per-feature distributions are reproduced in the window: draw sizes and shapes from distributions fitted to the
  quantiles (for example lognormal from p50 and p95) and clip to `min`/`max`. Edge statistics set how jagged the
  outlines are and how far apart their vertices lie; hole statistics set how many holes to cut and how big.
- Structure statistics tell what a polygon is made of. A `mean_width_m` much smaller than √area, an
  `erosion_area_share` that drops to near 0 at a small distance, low `convexity` and several bays mean the feature
  is a network of narrow corridors of about that width, not a solid blob; elongated holes are the gaps enclosed
  where corridors meet at both ends. Build such features from their corridors so the statistics come out right,
  and compare the result's width and erosion with the statistics.
- Centreline statistics give the construction directly: draw a skeleton with about `endpoints_per_feature` ends
  and `junctions_per_feature` junctions, branches of `branch_length_m` and `centerline_sinuosity`, buffer each
  branch by half its `local_width_m` and union. A high `branch_aspect` with a low `width_cv` means even corridors
  (for example ski runs); a low `branch_aspect` with a high `width_cv` and a low `neck_ratio` means a compact body
  with short, wide lobes joined by narrow necks (for example fields). Branch statistics are pooled over branches,
  not features.
- Layout statistics choose the window and the count: `cluster_extent_m` and `nearest_neighbour_m` size the window,
  and the spacing decides how many features fall inside it; `share_by_region` gives the place. Never pack features
  closer than the statistics allow just to show more of them.
- Relations are reproduced as rules in the code (no overlap, about this share touching, this spacing).
- Attribute histograms become weights in the generator or in `choice` rules.
- `record_count` and national totals are context only; the preview is a window, not the whole dataset.

## Checks run by `generate` (all must pass)

Layers present for every geometry column; geometry type, CRS and dimensions equal the contract; 1-100 records
per table; required columns have no nulls; primary keys are unique; geometries valid and non-empty; every vertex
inside the scene window; `geography` columns densified; derived geometries equal their derivation; every layer is
marked SYNTHETIC=YES.

Output in `out/<contract-id>/`: `spec.scene.yaml`, `generator.py`, `preview.gpkg`, `preview.png`,
`web/preview__<layer>.geojson`, `contract.yaml`, `report.json` (with SHA-256 of the spec and the generator). The
bundle directory and the scene spec's `contract` value both use the contract's ODCS `id`.
