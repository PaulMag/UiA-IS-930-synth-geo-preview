"""Generate a synthetic GeoPackage for the N50 data contract.

    uv run python scripts/make_n50_gpkg.py [--contract contracts/n50.yaml] [--out out/n50.gpkg] [--count 30] [--seed 1]

One layer is written per table in the contract (commented-out tables are ignored by YAML), named after
`physicalName`. Geometries are polygons in the CRS given by the contract.
"""
import argparse
import math
import os

import numpy as np
import pyogrio
import shapely
import yaml
from pyproj import CRS, Transformer

# Ski areas (lon, lat, typical downhill heading in degrees); slopes are placed around each centre.
RESORTS = [(8.37, 60.86, 160), (12.27, 61.31, 100), (8.20, 60.53, 210)]
RESORT_RADIUS_M = 2500
DATE_RANGE = (np.datetime64("2018-01-01"), np.datetime64("2026-06-30"))

# Assumed value sets; the contract only says "string".
MALEMETODE = ["Fotogrammetri", "Digitalisert fra kart", "Målt i felt"]
NOYAKTIGHET = ["20", "50", "100", "200"]
VANNBREDDE = ["Smal", "Bred"]


def slope_polygon(rng, heading, length, width, n=20):
    """Elongated, slightly bent, star-shaped outline in a local frame (x = east, y = north, metres)."""
    t = np.sort(rng.uniform(0, 2 * math.pi, n))
    r = rng.uniform(0.85, 1.0, n)
    u = length / 2 * np.cos(t) * r
    v = width / 2 * np.sin(t) * r
    v = v + rng.uniform(-0.4, 0.4) * width * (u / (length / 2)) ** 2   # shear keeps the ring simple
    a = math.radians(90 - heading)                                       # compass heading -> math angle
    x = u * math.cos(a) - v * math.sin(a)
    y = u * math.sin(a) + v * math.cos(a)
    return np.column_stack([x, y])


def place_slopes(rng, n, to_target):
    """Polygons in the target CRS, clustered around ski areas without overlapping each other."""
    placed = []
    local = [[] for _ in RESORTS]   # accepted polygons per resort, in that resort's local frame
    for i in range(n):
        k = i % len(RESORTS)
        lon, lat, heading = RESORTS[k]
        aeqd = CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs")
        to_t = Transformer.from_crs(aeqd, to_target, always_xy=True)
        for _ in range(500):
            ring = slope_polygon(rng, heading + rng.normal(0, 20), rng.uniform(500, 1500), rng.uniform(80, 250))
            ang, dist = rng.uniform(0, 2 * math.pi), RESORT_RADIUS_M * math.sqrt(rng.uniform())
            ring = ring + [dist * math.cos(ang), dist * math.sin(ang)]
            g = shapely.Polygon(ring)
            if g.is_valid and not any(g.intersects(o) for o in local[k]):
                local[k].append(g)
                x, y = to_t.transform(ring[:, 0], ring[:, 1])
                placed.append(shapely.Polygon(np.column_stack([x, y])))
                break
        else:
            raise RuntimeError("could not place slope without overlap; reduce --count")
    return placed


def field_values(name, prop, table, rng, n, ctx):
    """Plausible values per property name, falling back to the logicalType."""
    kind = prop.get("logicalType")
    if name == "objid":
        return rng.choice(np.arange(100_000, 1_000_000), n, replace=False).astype(np.int64)
    if name == "objtype":
        label = table["name"].removeprefix("N50 ").strip()
        return np.array([label[:1].upper() + label[1:]] * n, dtype=object)
    if name == "oppdateringsdato":
        span = (DATE_RANGE[1] - DATE_RANGE[0]).astype(int)
        ctx["updated"] = DATE_RANGE[0] + rng.integers(0, span + 1, n).astype("timedelta64[D]")
        return ctx["updated"]
    if name == "datafangstdato":   # captured before it was last updated
        updated = ctx.get("updated", np.full(n, DATE_RANGE[1]))
        return updated - rng.integers(0, 365 * 5, n).astype("timedelta64[D]")
    if name == "malemetode":
        return rng.choice(MALEMETODE, n).astype(object)
    if name == "noyaktighet":
        return rng.choice(NOYAKTIGHET, n).astype(object)
    if name == "vannbredde":
        return rng.choice(VANNBREDDE, n).astype(object)
    if name == "hoyde":   # metres above sea level
        return rng.integers(0, 1500, n).astype(np.int64)
    if kind == "integer":
        return rng.integers(1, 1000, n).astype(np.int64)
    if kind in ("number", "decimal", "float", "double"):
        return np.round(rng.uniform(0, 100, n), 2)
    if kind == "date":
        return DATE_RANGE[0] + rng.integers(0, 3000, n).astype("timedelta64[D]")
    if kind == "boolean":
        return rng.random(n) < 0.5
    return np.array([f"{name}-{i + 1:04d}" for i in range(n)], dtype=object)


def main():
    ap = argparse.ArgumentParser(description="Synthetic GeoPackage for the N50 data contract")
    ap.add_argument("--contract", default="contracts/n50.yaml")
    ap.add_argument("--out", default="out/n50.gpkg")
    ap.add_argument("--count", type=int, default=30, help="features per layer")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    with open(args.contract, encoding="utf-8") as f:
        contract = yaml.safe_load(f)
    rng = np.random.default_rng(args.seed)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    if os.path.exists(args.out):
        os.remove(args.out)
    meta = {"SYNTHETIC": "YES", "CONTRACT_ID": str(contract["id"])}

    for table in contract["schema"]:
        props = table["properties"]
        geo = [p for p in props if p.get("logicalType") in ("geometry", "geography")]
        if len(geo) != 1 or geo[0]["logicalTypeOptions"]["subType"].lower() != "polygon":
            raise SystemExit(f"{table['name']}: only tables with exactly one Polygon column are supported")
        opts = geo[0]["logicalTypeOptions"]
        crs = CRS.from_user_input(opts.get("crs", "EPSG:4326"))
        layer = table.get("physicalName", table["name"])

        polygons = place_slopes(rng, args.count, crs)
        ctx = {}
        # Dates are generated in contract order, so datafangstdato must follow oppdateringsdato.
        ordered = sorted((p for p in props if p not in geo), key=lambda p: p["name"] == "datafangstdato")
        columns = {p["name"]: field_values(p["name"], p, table, rng, args.count, ctx) for p in ordered}
        names = [p["name"] for p in props if p not in geo]

        pyogrio.raw.write(
            args.out, shapely.to_wkb(polygons), field_data=[columns[n] for n in names], fields=names,
            layer=layer, driver="GPKG", geometry_type="Polygon", crs=crs.to_string(),
            promote_to_multi=False, layer_metadata=meta,
            layer_options={"GEOMETRY_NAME": "geom", "DESCRIPTION": "Synthetic data - not real N50 data."})
        print(f"{layer}: {args.count} features")

    print("wrote", args.out)


if __name__ == "__main__":
    main()
