---
name: synth-geo-preview
description: Create a synthetic preview of a geodata dataset from an Open Data Contract Standard (ODCS) YAML data contract. Use when given a contract in contracts/ (or pasted ODCS YAML) and asked to make, generate or update a preview, a sample, synthetic data or a scene spec. You write a scene spec to out/<id>/spec.scene.yaml and run the generate toolkit; you never write geometry or data files by hand.
---

# Synthetic geodata preview from a data contract

The real data is not available. The preview is made-up data that has exactly the same structure as the real data
(same tables, columns, geometry types, CRS and dimensions), shown at a glance in a 400 x 400 px render.

You do **not** generate the data. You write a small YAML **scene spec**. The toolkit in
`src/synth_geo_preview/generate.py` builds, validates and renders the preview deterministically.

```
contracts/<id>.yaml  --(you read)-->  out/<id>/spec.scene.yaml  --(uv run generate)-->  out/<id>/
```

## Steps

1. **Read the contract** (`contracts/<id>.yaml`). For every table note:
   - `physicalName`, `description` (this tells you what the data is and where/how big it should look),
   - each property's `logicalType`, `required`, `primaryKey`, `description`, and for geometry/geography columns
     `logicalTypeOptions` (`subType`, `crs`, `dimensions`).
2. **Choose the scene**: a real-world place that fits the description, a `center` (lon/lat in WGS84) and an
   `extent_m` (side of a square window in metres). Everything is generated inside this window, with no outliers.
   Pick the size from the context: parcels ~1-2 km, a town ~10-20 km, municipalities/counties ~40-150 km, flight
   tracks ~240 km. The preview must be readable in 400 x 400 px and have **10-100 records per table**.
   If the contract's CRS has a limited area of use (for example EPSG:28992 = Netherlands, EPSG:25832 = Central
   Europe/Norway south), the centre must be inside it.
3. **Pick a generator per table** and **a rule for every geometry column** (see [reference.md](./reference.md)).
   For regular gridded counts or densities, use `grid_cells`; set its cell size and dimensions so there are 10–100 cells, then use `scaled_entity_field` to map the generator's normalized spatial intensity to a plausible synthetic count/density range. Add `render.color_by` for a sequential colour map so the spatial variation is visible.
   For point datasets classified into groups, use `classified_points` with a `groups` list and optional weights, map its
   `group` structural field to the contract's category/code attribute, and set `render.color_by` to that property with
   a discrete palette such as `tab10`. Categorical point colours and a category legend are shown in both previews.
4. **Write an attribute rule for every non-geometry column**, using values that are realistic for the
   description (real-sounding names, plausible ranges, sensible dates). See [reference.md](./reference.md).
5. **Save** the spec as `out/<contract id>/spec.scene.yaml`. Create `out/<contract id>/` if it does not exist.
   The version-controlled files in `specs/` are examples for reference only; do not use them as workflow inputs.
6. **Run and fix until every check passes** (run from the repository root):
   ```
   uv run generate --contract contracts/<id>.yaml --out out
   ```
   Exit code `0` = all checks passed, `1` = a check failed (fix the spec and re-run), `2` = the spec is invalid
   for the contract (the messages say what to change). Warnings such as "no attribute rule" mean you missed a
   column; fix them too.
7. **Look at the result**: `out/<id>/preview.png` must show *every* geometry column. Optionally view it in the
   catalog with `uv run catalog`.

## Hard rules

- **Geometry type is strict.** The generated geometry must match the contract: same `subType`, `crs` and
  `dimensions` (2 or 3). A Polygon column never gets lines or points. A `MultiPolygon` column accepts the
  Polygon generators (they are promoted automatically). The toolkit enforces this, so a failed check means your
  spec is wrong, not the toolkit.
- **Every geometry column must be shown.** Each geometry/geography property needs an entry under `geometry:`.
  If a table has a second geometry column (for example a centroid or capital point), derive it from the main one.
  Do not leave any out.
- **Only one geometry is produced per entity** (`from: entity`). A second geometry column in the same table must
  use `derive:` (`centroid`, `point_on_surface`, `start_point`, `end_point`); use `point_on_surface` instead of
  `centroid` when the point must lie inside the polygon (a capital, a seat, a label point).
- **Respect the contract's metadata**: `required` columns never get nulls; `primaryKey` columns must be unique
  (for `from_list` that means at least as many values as records); numbers, dates and booleans must match
  `logicalType`.
- **Keep it synthetic and honest**: names may be real-sounding but the data is invented. Do not copy real
  records. The toolkit stamps the output as SYNTHETIC; do not remove that.
- **Do not edit the toolkit or the contract** to make a spec pass. If something the contract needs is not
  supported, say so and stop instead of working around it.
- The scene spec at `out/<id>/spec.scene.yaml` is the only file the AI writes in `out/`; the toolkit generates
  the rest of the bundle. `out/` is git-ignored.

## Spec skeleton

```yaml
spec_version: 1
contract: <contract id>            # must equal the contract's `id`
seed: 12345                        # any integer; same seed = same preview
label: "Synthetic preview"

scene:
  description: >
    Why this place and window size.
  center: {lon: 8.00, lat: 58.15}  # WGS84
  extent_m: 40000                  # side of the square window, metres

tables:
  <table name>:                    # every table in the contract, by `name` (not physicalName)
    generator: partition_areas     # see reference.md
    # always set fractal_dimension for partition_areas (see below)
    params: {splits: [3, 4], jitter_m: 2500, fractal_dimension: 1.15}
    geometry:
      <geometry column>: {from: entity}
      <second geometry column>: {derive: point_on_surface, of: <geometry column>}
    attributes:
      <column>: {type: from_list, values: [...]}
```

For a gridded count or density contract, the table can instead use this pattern:

```yaml
tables:
  <table name>:
    generator: grid_cells
    params: {rows: 10, columns: 10, cell_size_m: 1000, hotspots: 2, spread_m: 2500}
    geometry:
      <polygon column>: {from: entity}
    attributes:
      <cell id>: {type: pattern, pattern: "CELL-{row:02d}-{column:02d}"}
      <count or density column>: {type: scaled_entity_field, field: intensity, range: [1, 3000], decimals: 0}
    render: {color_by: <count or density column>, palette: YlOrRd}
```

`rows * columns` must be between 10 and 100. The cells are snapped to the polygon geometry's projected, metre-based
CRS grid, so leave margin in `scene.extent_m` for the aligned grid to fit. `grid_cells` creates a synthetic hotspot
pattern, not a reconstruction of actual counts; choose a plausible numeric range from the contract and describe
the invented preview honestly.

## Choosing `fractal_dimension` (partition_areas)

Always put `fractal_dimension` in the `params` of a `partition_areas` table. It controls how jagged the borders are
(1.0 = straight, higher = more wiggly; allowed 1.0–1.2). Pick it from what the contract describes:

| Borders described as | Value |
|---|---|
| Surveyed, geometric, administrative lines (cadastral zones, planning areas, postal zones) | 1.0–1.05 |
| Typical administrative borders, no hint (counties, municipalities, districts) | 1.10–1.15 |
| Follow natural features: rivers, coastlines, ridges, fjords, forest edges, watersheds | 1.15–1.2 |

Mention the choice and why in `scene.description`.

## Worked examples (in this repository)

| Contract | Spec | Shows |
|---|---|---|
| `contracts/cadastral-parcels.yaml` | `specs/cadastral-parcels.scene.yaml` (reference) | polygons + derived centroid point |
| `contracts/species-observations.yaml` | `specs/species-observations.scene.yaml` (reference) | several tables, polygons, scattered points, a non-spatial table, `lookup_within` |
| `contracts/flight-trajectories.yaml` | `specs/flight-trajectories.scene.yaml` (reference) | 3D lines, `geography` columns |
| `contracts/norway-population-grid.yaml` | `specs/norway-population-grid.scene.yaml` (reference) | aligned grid cells with scaled counts and a colour map |
| `contracts/norway-buildings.yaml` | `specs/norway-buildings.scene.yaml` (reference) | point buildings, categorical code colours and hover attributes |

Read the example closest to your contract before writing a new spec. Full option lists are in
[reference.md](./reference.md).
