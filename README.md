# Synthetic geodata previews

Prototype for generating **synthetic previews** of non-public geodata for a data catalog. An AI reads an
[ODCS](https://bitol-io.github.io/open-data-contract-standard/) data contract and writes a small *scene spec*
(YAML) and a *generator module* (Python) tailored to the contract. The `uv run generate` command runs the generator
and turns the result into a deterministic, validated preview that shows every geometry property of the contract.

## Setup

Requires [uv](https://docs.astral.sh/uv/). All dependencies (including GDAL, bundled in `pyogrio`) are installed
from wheels; no QGIS/OSGeo4W or system GDAL is needed.

```
uv sync
```

## Create a preview with AI

Put the data contract in `contracts/`, open the repository in an AI assistant that supports skills (for example
GitHub Copilot or Claude Code) and prompt it:

```
Use the synth-geo-preview skill to create a preview for counties.yaml.
```

The skill tells the AI to read the contract, write the scene spec to `out/<contract-id>/spec.scene.yaml` and one
generator function per table to `out/<contract-id>/generator.py`, run the tool below and fix both until all checks
pass. The ODCS `id` names the bundle and is also used in `spec.contract`; the source filename only identifies which
contract file to read. The spec, generator and generated preview are kept together as one bundle. The AI never
writes geometry or data files by hand; the geometry comes from the generator code it writes for that contract. A
[reference scene spec](examples/scene-spec.reference.yaml) and
[reference generator](examples/generator.reference.py) show the format, but are not used as workflow input.

`generator.py` is run by `uv run generate` in the same Python process, so review it like any other code before
running it.

Optionally, put aggregate statistics about the real data in `stats/<contract-id>.yaml` (no individual records).
The skill then uses them for sizes, shapes, spacing and attribute frequencies instead of its own assumptions. The
suggested statistics per geometry type are listed in the skill's `reference.md`;
[stats/n50-arealdekke.yaml](stats/n50-arealdekke.yaml) is an illustrative example with invented numbers.

The skill is stored twice because the assistants look in different places: `.github/skills/synth-geo-preview/`
(GitHub Copilot) and `.claude/skills/synth-geo-preview/` (Claude Code). Keep the two copies identical. The project
instructions are in `AGENTS.md`; `CLAUDE.md` imports it for Claude Code.

## Usage (manual)

Write or edit the scene spec at `out/cadastral-parcels/spec.scene.yaml` and the generator at
`out/cadastral-parcels/generator.py` (create the folder if needed; the files in `examples/` work for this
contract), then run:

```
uv run generate --contract contracts/cadastral-parcels.yaml --out out
```

Outputs in `out/<contract-id>/`:

| File | Purpose |
| --- | --- |
| `spec.scene.yaml` | Scene spec used to generate this preview |
| `generator.py` | Table generator functions used to generate this preview |
| `preview.gpkg` | One layer per geometry property (`<physicalName>__<column>`), plus plain tables for non-spatial tables |
| `preview.png` | 400x400 render of all geometry layers, stamped "Synthetic preview" |
| `web/preview__<layer>.geojson` | WGS84 (RFC 7946) copy of each layer for web maps |
| `contract.yaml` | Copy of the data contract the preview was made from |
| `report.json` | Provenance (spec and generator hashes, seed, version) and validation results |

Exit codes: `0` all checks passed, `1` a check failed, `2` the spec is invalid for the contract or the generator
failed.

## Demo catalog

```
uv run catalog
```

Serves the page (`src/synth_geo_preview/catalog.html`) on http://127.0.0.1:8000. The catalog always lists contracts
from `contracts/`, even before any preview is generated or `out/` exists. If a matching bundle exists in
`out/<contract-id>/`, its thumbnail, map, checks and files appear as optional preview details. The
current source contract is shown directly from `contracts/`; the copy inside a bundle records which contract was
used to generate that preview. The catalog flags a preview when its contract copy differs from the current source.
The catalog builds `/index.json` from contract IDs and checks `out/` for matching preview bundles. A local
server is needed because browsers block `fetch()` for files opened directly from disk. The page loads Leaflet from a CDN.

Render any GeoPackage to a PNG:

```
uv run render data.gpkg -o data.png --legend --label "Synthetic preview"
```

## Layout

- `src/synth_geo_preview/generate.py` - spec validation, generator loading and geometry helpers, GeoPackage/GeoJSON
  output, verification
- `src/synth_geo_preview/render.py` - PNG renderer
- `src/synth_geo_preview/catalog.py`, `catalog.html` - demo catalog page and local server
- `contracts/` - example data contracts (input)
- `stats/` - optional aggregate statistics per contract id (input)
- `examples/scene-spec.reference.yaml`, `examples/generator.reference.py` - version-controlled reference bundle
  input for the cadastral-parcels contract (reference only)
- `out/` - generated previews (git-ignored)
