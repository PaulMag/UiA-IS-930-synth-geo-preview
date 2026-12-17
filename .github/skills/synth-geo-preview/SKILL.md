---
name: synth-geo-preview
description: Create a synthetic preview of a geodata dataset from an Open Data Contract Standard (ODCS) YAML data contract. Use when given a contract in contracts/ (or pasted ODCS YAML) and asked to make, generate or update a preview, a sample, synthetic data, a scene spec or a generator. You write a scene spec and a Python generator module tailored to the contract to out/<contract-id>/ and run the generate toolkit; you never write geometry or data files by hand.
---

# Synthetic geodata preview from a data contract

The real data is not available. The preview is made-up data that has exactly the same structure as the real data
(same tables, columns, geometry types, CRS and dimensions), shown at a glance in a 400 x 400 px render.

You write two files in `out/<contract-id>/`. The toolkit (`src/synth_geo_preview/generate.py`) does the rest
(it runs your code, projects to the contract's CRS, writes, validates and renders) deterministically:

- **`generator.py`**: one Python function per table that builds that table's records (geometry plus any
  structural values). Write it **for this contract**. There is no fixed set of generators to choose from: design the
  shapes, layout, density and spatial variation so they look like plausible real data of the kind the contract
  describes.
- **`spec.scene.yaml`**: the scene (place and window), seed, which function builds each table, how geometry
  columns map to the function's output, attribute rules and optional colouring.

```
contracts/<filename>.yaml  --(you read)-->  out/<contract-id>/spec.scene.yaml + generator.py  --(uv run generate)-->  out/<contract-id>/
```

Geometry always comes from code you write, never from coordinates or data files written by hand.

## Steps

1. **Read the contract** (`contracts/<filename>.yaml`). Use the `id` in the contract as the bundle name under
   `out/` and as the value for `spec.contract`; the filename only identifies the source file to read.
   For every table note:
   - `physicalName`, `description` (this tells you what the data is and where/how big it should look),
   - each property's `logicalType`, `required`, `primaryKey`, `description`, and for geometry/geography columns
     `logicalTypeOptions` (`subType`, `crs`, `dimensions`).
     If `stats/<contract-id>.yaml` exists, read it too: aggregate statistics about the real data (format in
     [reference.md](./reference.md#statistics-file)). Statistics take precedence over your own assumptions.
2. **Choose the scene**: a real-world place that fits the description, a `center` (lon/lat in WGS84) and an
   `extent_m` (side of a square window in metres). Everything is generated inside this window, with no outliers.
   Pick the size from the context: parcels ~1-2 km, a town ~10-20 km, municipalities/counties ~40-150 km, flight
   tracks ~240 km. With statistics, place the window inside `bbox_wgs84` (preferably in a region with a large share)
   and size it from the cluster or spacing statistics. The preview must be readable in 400 x 400 px and have
   **1-100 records per table**. Prefer a window that shows several features, so the preview shows how they vary
   and relate, but only if they stay readable at that scale. When the features are large, sparse or far apart
   relative to their size, show a few or, if needed, a single feature at a readable scale rather than many
   unreadable specks or a layout denser than the real data. Explain the choice in `scene.description`.
   If the contract's CRS has a limited area of use (for example EPSG:28992 = Netherlands, EPSG:25832 = Central
   Europe/Norway south), the centre must be inside it.
3. **Decide what the data looks like.** From the table and property descriptions, the geometry types and general
   domain knowledge, make reasonable assumptions: what the real objects are, their shape and typical size, how
   they are laid out (a gap-free tiling, clusters, along a network, a regular grid, nested inside other features),
   how many fit in the window and how values vary in space. Do not stop to ask about details the contract leaves
   open; pick the most plausible interpretation and write the assumptions in `scene.description`. The contract is
   the context you are given. With statistics, copy the numbers you use into constants in `generator.py` (a
   comment names the statistic) and reproduce per-feature distributions (size, shape, orientation, vertex count),
   relations between features (overlap, touching, spacing) and attribute frequencies. Spatial totals describe the
   whole dataset; the window shows a typical part of it, so do not try to match `record_count`.
   Say in `scene.description` which statistics were used and which could not be reproduced.
4. **Write `out/<contract-id>/generator.py`**: one function per table that returns the records for that table,
   designed as described in [Designing the generator](#designing-the-generator) (interface in
   [reference.md](./reference.md)). Values that depend on the generated layout
   (the class of a point cluster, the count in a grid cell, the kind of a flight track, a parent area code) are
   computed here and returned as entity fields.
5. **Write an attribute rule for every non-geometry column** in the spec, using values that are realistic for the
   description (real-sounding names, plausible ranges, sensible dates). Use `entity_field` for values computed by
   the generator. See [reference.md](./reference.md).
6. **Save** the spec as `out/<contract-id>/spec.scene.yaml` next to `generator.py`. Create `out/<contract-id>/` if it
   does not exist. For format only, see the [reference scene spec](../../../examples/scene-spec.reference.yaml) and
   [reference generator](../../../examples/generator.reference.py); they are tailored to the cadastral-parcels
   contract and must not be copied for another contract.
7. **Run and fix until every check passes** (run from the repository root):
   ```
   uv run generate --contract contracts/<filename>.yaml --out out
   ```
   Exit code `0` = all checks passed, `1` = a check failed (fix the generator or spec and re-run), `2` = the spec
   is invalid for the contract or `generator.py` failed (the messages and traceback say what to change). Warnings
   such as "no attribute rule" mean you missed a column; fix them too.
8. **Look at the result**: `out/<contract-id>/preview.png` must show _every_ geometry column and look like the kind
   of data the contract describes. If it does not, improve the generator. Optionally view it in the catalog with
   `uv run catalog`.

## Hard rules

- **Geometry type is strict.** The generated geometry must match the contract: same `subType`, `crs` and
  `dimensions` (2 or 3). A Polygon column never gets lines or points. A Point, LineString or Polygon is promoted
  automatically to its Multi type when the column needs it. The toolkit enforces this, so a failed check means your
  generator or spec is wrong, not the toolkit.
- **Every geometry column must be shown.** Each geometry/geography property needs an entry under `geometry:`.
  Do not leave any out.
- **Geometry rules:** `{from: entity}` takes the function's `"main"` geometry; `{from: entity, geom: <key>}` takes
  another key the function returned. `{derive: ..., of: <column>}` computes a point from another column
  (`centroid`, `point_on_surface`, `start_point`, `end_point`). Use `derive` only when the column really is that
  computed point (a centroid, a label point, a track's start or end). Real places inside a feature (a capital, a
  seat, a station) are generated in the function as their own geometry, placed where such places plausibly are
  (often off-centre, near coast, rivers, roads or other settlements), and checked to lie inside the feature when the
  contract says so.
- **Stay inside the window and the record limits:** every vertex inside the square of side `extent_m` around the
  centre (local coordinates within `±ctx.half`), and **1-100 records per table**.
- **Respect the contract's metadata**: `required` columns never get nulls; `primaryKey` columns must be unique
  (for `from_list` that means at least as many values as records); numbers, dates and booleans must match
  `logicalType`.
- **Deterministic code:** use only `ctx.rng` for randomness (or a generator seeded from it). No unseeded
  `random`/`numpy` randomness, clock, environment, files or network; the same seed and files give the same preview.
- **Generator code only computes and returns records.** It runs inside the toolkit's process: no file or network
  I/O, no subprocesses, no imports beyond the Python standard library, `shapely`, `numpy`, `pyproj` and
  `entity`/`point`/`poly` from `synth_geo_preview.generate`.
- **Keep it synthetic and honest**: names may be real-sounding but the data is invented. Do not copy or load real
  records. The toolkit stamps the output as SYNTHETIC; do not remove that.
- **Do not edit the toolkit or the contract** to make a preview pass. If the contract needs something the toolkit
  cannot write or check (for example an unsupported geometry type), say so and stop instead of working around it.
- `spec.scene.yaml` and `generator.py` in `out/<contract-id>/` are the only files the AI writes in `out/`; the
  toolkit generates the rest of the bundle. `out/` is git-ignored.

## Spec skeleton

```yaml
spec_version: 1
contract: <contract-id> # must equal the contract's `id`
seed: 12345 # any integer; same seed = same preview
label: "Synthetic preview"

scene:
  description: >
    Why this place and window size; what the data is assumed to look like and why.
  center: { lon: 8.00, lat: 58.15 } # WGS84
  extent_m: 40000 # side of the square window, metres

tables:
  <table name>: # every table in the contract, by `name` (not physicalName)
    generator: <function name> # a function in generator.py
    params: {} # optional, passed to the function as ctx.params
    geometry:
      <geometry column>: { from: entity }
      <second geometry column>: { from: entity, geom: <key> } # or { derive: centroid, of: <geometry column> }
    attributes:
      <column>: { type: from_list, values: [...] }
      <column computed by the generator>: { type: entity_field, field: <field> }
    render: { color_by: <column>, palette: YlOrRd } # optional, see reference.md
```

## Generator skeleton

```python
"""Synthetic preview generator for <contract-id>: what is generated and why it looks like this."""
from synth_geo_preview.generate import entity, point, poly


def <function name>(ctx):
    rng, half = ctx.rng, ctx.half              # local frame: x east, y north, metres, inside [-half, half]
    records = []
    for i in range(...):
        geom = ...                             # shapely geometry built for this kind of data
        records.append(entity({"main": geom}, kind=..., count=...))
    return records
```

Tables without geometry return `[entity(field=...) for ...]` (or `entity()` without fields).

## Designing the generator

There are no recipes. Design each function from this contract's description:

1. Write down (in the module docstring) what the real features are and the **two or three visual traits** that make
   them recognisable at 400 x 400 px: for example how big they are and how much that varies, whether they cover
   the area or leave gaps, how their edges look, how they relate to terrain, coast, roads or each other, and how
   attribute values vary in space.
2. Choose a construction that produces exactly those traits. Different kinds of data should get different
   constructions; datasets that only share a geometry type (for example counties, municipalities and survey
   districts are all polygons) still differ in scale, shape, hierarchy and border character.
3. Check the PNG against the traits you wrote down, not only against the checks.

Do not open or reuse `generator.py` from other bundles in `out/`, and do not copy the reference generator; each
contract gets a generator written from scratch. The full interface and rule options are in
[reference.md](./reference.md).
