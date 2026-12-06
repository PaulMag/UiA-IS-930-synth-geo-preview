# Synthetic geodata previews

Prototype for generating **synthetic previews** of non-public geodata for a data catalog. An AI reads an
[ODCS](https://bitol-io.github.io/open-data-contract-standard/) data contract and writes a small *scene spec*
(YAML). The `uv run generate` command turns the spec into a deterministic, validated preview that shows every geometry
property of the contract.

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

The skill tells the AI to read the contract, write the scene spec to
`out/<contract-id>/spec.scene.yaml`, run the tool below and fix the spec until all checks pass. The ODCS `id`
names the bundle and is also used in `spec.contract`; the source filename only identifies which contract file to
read. The spec and generated preview are kept together as one bundle. The AI never writes geometry itself. A single
[reference scene spec](examples/scene-spec.reference.yaml) shows the format, but is not used as a workflow input.

The skill is stored twice because the assistants look in different places: `.github/skills/synth-geo-preview/`
(GitHub Copilot) and `.claude/skills/synth-geo-preview/` (Claude Code). Keep the two copies identical. The project
instructions are in `AGENTS.md`; `CLAUDE.md` imports it for Claude Code.

## Usage (manual)

Write or edit the scene spec at `out/cadastral-parcels/spec.scene.yaml` (create the folder if needed), then run:

```
uv run generate --contract contracts/cadastral-parcels.yaml --out out
```

Outputs in `out/<contract-id>/`:

| File | Purpose |
| --- | --- |
| `spec.scene.yaml` | Scene spec used to generate this preview |
| `preview.gpkg` | One layer per geometry property (`<physicalName>__<column>`), plus plain tables for non-spatial tables |
| `preview.png` | 400x400 render of all geometry layers, stamped "Synthetic preview" |
| `web/preview__<layer>.geojson` | WGS84 (RFC 7946) copy of each layer for web maps |
| `contract.yaml` | Copy of the data contract the preview was made from |
| `report.json` | Provenance (spec hash, seed, version) and validation results |

Exit codes: `0` all checks passed, `1` a check failed, `2` the spec is invalid for the contract.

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

- `src/synth_geo_preview/generate.py` - spec validation, generators, GeoPackage/GeoJSON output, verification
- `src/synth_geo_preview/render.py` - PNG renderer
- `src/synth_geo_preview/catalog.py`, `catalog.html` - demo catalog page and local server
- `contracts/` - example data contracts (input)
- `examples/scene-spec.reference.yaml` - one version-controlled scene spec for reference only
- `out/` - generated previews (git-ignored)
