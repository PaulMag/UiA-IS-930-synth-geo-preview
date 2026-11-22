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

## Usage

```
cd synthetic_preview
uv run synth-preview --contract contracts/cadastral-parcels.yaml --spec specs/cadastral-parcels.scene.yaml --out out
```

Outputs in `out/`:

| File | Purpose |
| --- | --- |
| `<id>_preview.gpkg` | One layer per geometry property (`<physicalName>__<column>`), plus plain tables for non-spatial tables |
| `<id>_preview.png` | 400x400 render of all geometry layers, stamped "Synthetic preview" |
| `web/<id>_preview__<layer>.geojson` | WGS84 (RFC 7946) copy of each layer for web maps |
| `<id>_preview.report.json` | Provenance (spec hash, seed, version) and validation results |

Exit codes: `0` all checks passed, `1` a check failed, `2` the spec is invalid for the contract.

Render any GeoPackage to a PNG:

```
uv run render-preview data.gpkg -o data.png --legend --label "Synthetic preview"
```

## Layout

- `src/prosjektoppgave/synth_preview.py` - spec validation, generators, GeoPackage/GeoJSON output, verification
- `src/prosjektoppgave/render.py` - PNG renderer
- `synthetic_preview/contracts/` - example data contracts
- `synthetic_preview/specs/` - example scene specs (format reference)
