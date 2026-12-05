# Scene spec reference

Source of truth: `src/synth_geo_preview/generate.py` (`GENERATORS`, `DERIVES`, `ATTR_TYPES`, `MEASURES`,
`check_spec`). If this file and the code disagree, the code wins.

Generators work in a local metric frame centred on `scene.center` (x = east, y = north, metres) and the toolkit
projects the result into each column's CRS. `scene.geography_max_segment_m` (default 1000) is the maximum vertex
spacing for `geography` columns.

## Generators (`tables.<name>.generator` + `params`)

| Generator | Produces | `params` |
|---|---|---|
| `partition_areas` | Polygons that tile the whole window with shared borders (no gaps or overlaps): countries, counties, municipalities, districts, zones | `splits` (required): list, e.g. `[3, 4]` = 3 regions each split into 4 = 12 polygons; `jitter_m` (default 0) moves the corners, keep it well below the cell size; `fractal_dimension` (default 1.15, range 1.0–1.2): roughness of the borders, 1.0 = straight lines; `vertex_spacing_m` (default extent/400): finest detail of the borders; `first_axis`: `x` or `y` (default `x`) |
| `block_subdivision` | Polygons: street blocks cut into small irregular parcels (cadastral parcels, buildings, plots) | `columns` (3), `rows` (3), `road_width_m` (12), `jitter_m` (10), `parcels_per_block` `[3, 6]`, `front_back_split_prob` (0.5) |
| `scatter_points` | Points in Gaussian clusters (observations, sensors, incidents, addresses) | `count` (required), `clusters` (4), `spread_m` (6 % of extent), `margin_m`, `min_separation_m` (0) |
| `classified_points` | Points grouped into spatial clusters by a categorical class (building types, facility classes, incident categories) | `count` (required), `groups` (required, unique class values), `weights` (one positive weight per group; defaults to equal), `spread_m` (3 % of extent), `margin_m` (defaults to spread), `min_separation_m` (0) |
| `grid_cells` | CRS-aligned square polygon cells for gridded counts or densities | `rows` (8), `columns` (8), `cell_size_m` (0.8 × extent / max(rows, columns)), `hotspots` (1), `spread_m` (20 % of extent); needs a projected metre-based polygon CRS, and the complete grid must fit inside the scene |
| `flight_tracks` | 3D LineStrings (Z) around an airport | `runway_heading_deg`, `departure_start_m`, `arrival_touchdown_m`; optional `departures`, `arrivals`, `overflights` |
| `rows` | Records without geometry (lookup tables, non-spatial tables) | `count` (required) |

Record count = number of entities the generator makes (for `partition_areas` the product of `splits`, for
`grid_cells` it is `rows * columns`, and for `block_subdivision` it depends on the parameters, so check the result).
It must be 10-100.

Generators also expose structural fields that attribute rules can read with `entity_field`:
`partition_areas`: `path` (e.g. `"2.3"`), `level1`, `level2`, ...; `block_subdivision`: `block`;
`scatter_points`: `cluster`; `grid_cells`: `row`, `column`, `intensity` (normalized 0–1, higher near synthetic
hotspots); `classified_points`: `group` (the selected class value); `flight_tracks`: `id`, `kind`.

Need a generator that does not exist (for example lines for roads, or point-in-polygon layouts)? Say so; do not
fake it with the wrong geometry type.

## Geometry rules (`tables.<name>.geometry.<column>`)

Every geometry/geography column in the contract needs one rule.

- `{from: entity}`: the generator's geometry. Use it for exactly one column per table.
- `{derive: <name>, of: <other geometry column>}`: computed from another column of the same record.

| `derive` | Result | Notes |
|---|---|---|
| `centroid` | Point | may fall outside concave polygons |
| `point_on_surface` | Point | always inside the polygon; best for capitals, seats and labels |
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
| `entity_field` | `field`: a structural field of the generator | `{type: entity_field, field: level1}` |
| `scaled_entity_field` | `field` (`intensity` from `grid_cells`), `range: [lo, hi]`, `decimals` (0) | `{type: scaled_entity_field, field: intensity, range: [1, 3000], decimals: 0}`: scale normalized grid intensity to a synthetic count or density range |
| `geometry_measure` | `of`: an entity-sourced geometry column; `measure`: `area` or `length`; `unit`: `m2`, `ha`, `km2` (area) or `m`, `km` (length); `decimals` (3) | `{type: geometry_measure, of: boundary, measure: area, unit: km2}`: use it for any column that is an area or length of the geometry, so the value matches the drawn shape |
| `lookup_within` | `table`, `geometry`, `of`, `field` | copies `field` from the record of an **earlier** table whose `geometry` polygon contains this record's point `of` |

Tables may optionally configure a numeric polygon colour map with `render: {color_by: <numeric column>, palette: <matplotlib colormap>}`.
The default numeric palette is `YlOrRd`; use a sequential palette for counts and densities. String or boolean fields can
colour point layers categorically; choose a discrete palette such as `tab10` or `Set1`. The map legend shows the
category values, and feature attributes remain available in hover tooltips.

Tips for plausible data:
- Derive values from the contract's descriptions: units, domains, enumerations, formats (IDs, codes, dates).
- Names that belong together (county and its capital) go in `from_list` lists in the same order, so row *n* of
  both columns refer to each other.
- Keep related columns consistent. Use `geometry_measure` for areas and lengths, `lookup_within` for values
  that must agree with another table's polygons.
- Tables in `spec.tables` must be ordered so that tables referenced by `lookup_within` come first.

## Checks run by `generate` (all must pass)

Layers present for every geometry column; geometry type, CRS and dimensions equal the contract; 10-100 records
per table; required columns have no nulls; primary keys are unique; geometries valid and non-empty; every vertex
inside the scene window; `geography` columns densified; derived geometries equal their derivation; every layer is
marked SYNTHETIC=YES.

Output in `out/<contract-id>/`: `spec.scene.yaml`, `preview.gpkg`, `preview.png`,
`web/preview__<layer>.geojson`, `contract.yaml`, `report.json`. The bundle directory and the scene spec's
`contract` value both use the contract's ODCS `id`.
