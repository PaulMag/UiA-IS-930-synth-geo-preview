# Synthetic geodata previews

Prototype for generating **synthetic previews** of non-public geodata for a data catalog. An AI reads an
[ODCS](https://bitol-io.github.io/open-data-contract-standard/) data contract and writes a small *scene spec*
(YAML). The `synth-preview` tool turns the spec into a deterministic, validated preview that shows every geometry
property of the contract.

## Setup

Requires [uv](https://docs.astral.sh/uv/). All dependencies (including GDAL, bundled in `pyogrio`) are installed
from wheels; no QGIS/OSGeo4W or system GDAL is needed.

```
uv sync
```

## Create a preview with AI

Put the data contract in `contracts/`, open the repository in an AI assistant that supports skills (for example
GitHub Copilot) and prompt it:

```
Use the synth-geo-preview skill to create a preview for counties.yaml.
```

The skill (`.github/skills/synth-geo-preview/`) tells the AI to read the contract, write the scene spec to
`out/<contract id>/spec.scene.yaml`, run the tool below and fix the spec until all checks pass. The spec and
generated preview are kept together as one bundle. The AI never writes geometry itself. A single
[reference scene spec](examples/scene-spec.reference.yaml) shows the format, but is not used as a workflow input.

## Usage (manual)

Write or edit the scene spec at `out/cadastral-parcels/spec.scene.yaml` (create the folder if needed), then run:

```
uv run generate --contract contracts/cadastral-parcels.yaml --out out
```

Outputs in `out/<contract id>/`:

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

Serves the page (`src/synth_geo_preview/catalog.html`) and `out/` on http://127.0.0.1:8000 and opens a catalog page that shows all previews at once. Click a card for an
interactive map (layer toggle, attribute tooltips on hover, optional OpenStreetMap basemap), the downloadable files and the data
contract. A local server is needed because browsers block `fetch()` for files opened directly from disk, and a page
cannot list a folder, so the server builds `/index.json` (the list of contracts in `out/`) on the fly. Each folder
in `out/` is a generated preview bundle, including the scene spec used to create it. The page loads Leaflet from a CDN.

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
