# Agent instructions

To create a synthetic preview from an Open Data Contract Standard (ODCS) data contract, use the
`synth-geo-preview` skill in `.github/skills/synth-geo-preview/` (Copilot) or `.claude/skills/synth-geo-preview/` (Claude Code). The two
copies must stay identical.

The sections below hold project context and working preferences that are not in the skill or the README.

## Project context

- UiA IS-930 project assignment (prosjektoppgave). Idea: an AI reads a data contract and writes a small scene
  spec; the deterministic Python script in `src/synth_geo_preview/` generates, validates and renders a synthetic
  preview for a data catalog. The AI never writes geometry or data files itself.
- Example contracts in `contracts/` (cadastral parcels, species observations, flight trajectories, counties,
  municipalities, Norway population grid, Norway forest-cover grid, Norway buildings). The single
  `examples/scene-spec.reference.yaml` file is a reference; the active spec is created at
  `out/<contract-id>/spec.scene.yaml`. Bundle names and `spec.contract` use the ODCS contract `id`.

## Report (`report/report.tex`)

- Written in **Norwegian bokmål**. Keep established English technical terms as they are (for example skill,
  seed, thumbnail, preview, proof of concept). Do not translate code, paths, URLs or the example prompt.
- **Do not compile the LaTeX** unless asked, and do not install LaTeX packages to fix formatting. Prefer
  solutions that need no extra packages.
- Style: concise, not wordy; justify design choices (why, not only what); avoid absolute statements, use
  hedged wording where something is an assessment (for example "virket som den enkleste løsningen").
- Figures are TikZ (styles `ai`, `tool`, `data`, `flow` in the preamble). `hyperref` uses `hidelinks`.
  Margins are set with `geometry`. Long URLs break via `\UrlBreaks`; long shell commands in `verbatim`
  are split with a trailing `\`.
- Keep the report's "Bruk av prototypen" section consistent with the README (the README is terse and says
  exactly what to do; the report explains a bit more about how it works).
- References must be written in the style of APA 7th (https://www.sikt.no/norsk-apa-referansestil)

## Design decisions (use these when explaining or documenting)

- **GeoPackage** (`preview.gpkg`) is the source of truth: native CRS, several layers, non-spatial tables, typed
  columns, 3D, SYNTHETIC metadata. `verify()` and the PNG renderer read it.
- **GeoJSON** (`web/*.geojson`) is a derived WGS84 (RFC 7946) copy for the Leaflet catalog. Coordinates are
  reprojected with pyproj; it is not validated and has no non-spatial tables.
- **PNG** is the static 400x400 thumbnail of all geometry layers.
- Alternatives considered: Shapefile (weak types, short names, no 3D), FlatGeobuf and GeoParquet (one layer
  per file). They are possible but need more work; this is an assessment, not sourced.
- Colouring (`render.color_by`): numeric fields need a polygon geometry (colour map), categorical string or
  boolean fields need a point geometry (palette with legend). Both PNG and Leaflet use the same colours.
- `classified_points` is the generic generator for classified points; `grid_cells` for counts or densities
  on a grid. Details are in the skill's `reference.md`.
- Norwegian building codes are three-digit numeric strings (Geonorge bygningstype, for example 111
  enebolig). The buildings contract uses EPSG:25833; that choice was **not** verified against an official
  Kartverket source.

## Working rules

- Run commands from the repository root. Setup is `uv sync`. Use `uv run generate`, `uv run catalog` and
  `uv run render`. The catalog needs a local server; stop it when done.
- `out/` is git-ignored. The AI writes only `out/<contract-id>/spec.scene.yaml` there; the toolkit
  generates the rest of each preview bundle. Do not edit generated artifacts by hand.
- Do not edit the toolkit or a contract just to make a spec pass. If the contract needs something unsupported,
  say so.
- This is a Windows machine using PowerShell: use backslash paths and Windows-compatible commands.
- Do not commit unless asked.
