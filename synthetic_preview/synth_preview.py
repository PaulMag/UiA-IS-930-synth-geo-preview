#!/usr/bin/env python
"""Synthetic data preview for an ODCS data contract (prototype).

    python synth_preview.py --contract contracts/x.yaml --spec specs/x.scene.yaml [--out out]

The AI reads the data contract and writes a small *scene spec* (YAML). This toolkit turns the spec into a
deterministic, validated preview:

    <out>/<id>_preview.gpkg            one layer per geometry property (+ plain tables for non-spatial tables)
    <out>/<id>_preview.png             400x400 render of every geometry layer, stamped "Synthetic preview"
    <out>/web/<id>_preview__*.geojson  WGS84 lon/lat copy of each layer (RFC 7946) for web maps
    <out>/<id>_preview.report.json     validation results

Needs GDAL (osgeo), PyYAML and matplotlib, e.g. the Python bundled with QGIS/OSGeo4W:
    cmd /c "call %LOCALAPPDATA%\\Programs\\OSGeo4W\\bin\\o4w_env.bat && python synth_preview.py ..."

Spec format: see specs/*.scene.yaml.  Generators work in a local metric frame centred on scene.center
(azimuthal-equidistant, x = east, y = north, metres) and are projected into each column's CRS from the contract.
"""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import random
import string
import sys

import yaml
from osgeo import gdal, ogr, osr

gdal.UseExceptions()
gdal.SetConfigOption("GDAL_PAM_ENABLED", "NO")   # keep metadata inside the .gpkg, never in .aux.xml side files
ogr.UseExceptions()
osr.UseExceptions()

VERSION = "0.1"
MIN_RECORDS, MAX_RECORDS = 10, 100

SUBTYPES = {
    "point": ogr.wkbPoint, "linestring": ogr.wkbLineString, "polygon": ogr.wkbPolygon,
    "multipoint": ogr.wkbMultiPoint, "multilinestring": ogr.wkbMultiLineString,
    "multipolygon": ogr.wkbMultiPolygon, "geometrycollection": ogr.wkbGeometryCollection,
}
PROMOTE = {ogr.wkbPoint: ogr.wkbMultiPoint, ogr.wkbLineString: ogr.wkbMultiLineString,
           ogr.wkbPolygon: ogr.wkbMultiPolygon}
FIELD_TYPES = {"string": ogr.OFTString, "integer": ogr.OFTInteger64, "number": ogr.OFTReal,
               "decimal": ogr.OFTReal, "float": ogr.OFTReal, "double": ogr.OFTReal,
               "date": ogr.OFTDate, "timestamp": ogr.OFTDateTime, "boolean": ogr.OFTInteger}


class SpecError(Exception):
    pass


# ----------------------------------------------------------------------------- contract

def load_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def is_geo(prop):
    return prop.get("logicalType") in ("geometry", "geography")


def geo_opts(prop):
    o = prop.get("logicalTypeOptions") or {}
    sub = o.get("subType")
    if not sub or sub.lower() not in SUBTYPES:
        raise SpecError(f"'{prop['name']}': unsupported or missing subType {sub!r}")
    return {"wkb": SUBTYPES[sub.lower()], "subtype": sub, "crs": o.get("crs", "EPSG:4326"),
            "dims": int(o.get("dimensions", 2)), "geography": prop["logicalType"] == "geography",
            "required": bool(prop.get("required"))}


def parse_contract(contract):
    tables = {}
    for t in contract.get("schema", []):
        props = t.get("properties", [])
        tables[t["name"]] = {"name": t["name"], "layer": t.get("physicalName", t["name"]),
                             "description": t.get("description", ""),
                             "props": {p["name"]: p for p in props}}
    return tables


def make_srs(code):
    s = osr.SpatialReference()
    s.SetFromUserInput(code)
    s.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return s


# ----------------------------------------------------------------------------- scene / geometry helpers

class Scene:
    def __init__(self, d):
        self.lon, self.lat = float(d["center"]["lon"]), float(d["center"]["lat"])
        self.extent = float(d["extent_m"])
        self.half = self.extent / 2
        self.max_segment_m = float(d.get("geography_max_segment_m", 1000))
        self.wgs84 = make_srs("EPSG:4326")
        self.aeqd = osr.SpatialReference()
        self.aeqd.ImportFromProj4(f"+proj=aeqd +lat_0={self.lat} +lon_0={self.lon} +x_0=0 +y_0=0 "
                                  "+datum=WGS84 +units=m +no_defs")
        self.aeqd.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        self._cts = {}

    def ct_to(self, code):
        if ("to", code) not in self._cts:
            self._cts[("to", code)] = osr.CoordinateTransformation(self.aeqd, make_srs(code))
        return self._cts[("to", code)]

    def ct_from(self, code):
        if ("from", code) not in self._cts:
            self._cts[("from", code)] = osr.CoordinateTransformation(make_srs(code), self.aeqd)
        return self._cts[("from", code)]

    def to_local(self, lon, lat):
        x, y, _ = osr.CoordinateTransformation(self.wgs84, self.aeqd).TransformPoint(lon, lat)
        return x, y


def poly(quad):
    ring = ogr.Geometry(ogr.wkbLinearRing)
    for x, y in list(quad) + [quad[0]]:
        ring.AddPoint_2D(x, y)
    g = ogr.Geometry(ogr.wkbPolygon)
    g.AddGeometry(ring)
    return g


def point(x, y):
    g = ogr.Geometry(ogr.wkbPoint)
    g.AddPoint_2D(x, y)
    return g


def iter_paths(g):
    t = ogr.GT_Flatten(g.GetGeometryType())
    if t == ogr.wkbPoint:
        yield [g.GetPoint() if g.Is3D() else g.GetPoint_2D()]
    elif t == ogr.wkbLineString:
        yield g.GetPoints()
    elif t == ogr.wkbPolygon:
        for i in range(g.GetGeometryCount()):
            yield g.GetGeometryRef(i).GetPoints()
    else:
        for i in range(g.GetGeometryCount()):
            yield from iter_paths(g.GetGeometryRef(i))


def split_quad(quad, n, rng, jitter_m, axis):
    """Split a convex quad [bl, br, tr, tl] into n sub-quads across `axis` with slightly slanted shared edges."""
    p0, p1, p2, p3 = quad
    a0, a1, b0, b1 = (p0, p1, p3, p2) if axis == "x" else (p0, p3, p1, p2)
    w = [rng.uniform(0.6, 1.4) for _ in range(n)]
    s = sum(w)
    t = [0.0]
    for wi in w:
        t.append(t[-1] + wi / s)
    length = math.dist(b0, b1) or 1.0
    jf = min(jitter_m / length, 0.3 * min(w) / s)
    ta = t
    tb = [t[0]] + [x + rng.uniform(-jf, jf) for x in t[1:-1]] + [t[-1]]
    lerp = lambda a, b, u: (a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u)
    A = [lerp(a0, a1, u) for u in ta]
    B = [lerp(b0, b1, u) for u in tb]
    if axis == "x":
        return [[A[i], A[i + 1], B[i + 1], B[i]] for i in range(n)]
    return [[A[i], B[i], B[i + 1], A[i + 1]] for i in range(n)]


def quad_area(q):
    return 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(q, q[1:] + q[:1]))


def entity(geoms=None, **fields):
    return {"geoms": geoms or {}, "fields": fields}


# ----------------------------------------------------------------------------- generators (local metric frame)

class Ctx:
    def __init__(self, rng, scene, params, table):
        self.rng, self.scene, self.params, self.table = rng, scene, params or {}, table
        self.half = scene.half


def gen_block_subdivision(c):
    """Blocks separated by roads, each cut into slightly irregular parcels (polygons)."""
    p, rng = c.params, c.rng
    cols, rows = int(p.get("columns", 3)), int(p.get("rows", 3))
    road, jitter = float(p.get("road_width_m", 12)), float(p.get("jitter_m", 10))
    lo, hi = p.get("parcels_per_block", [3, 6])
    split_prob = float(p.get("front_back_split_prob", 0.5))

    def spans(n):
        w = [rng.uniform(0.7, 1.3) for _ in range(n)]
        usable, pos, out = c.scene.extent - (n - 1) * road, -c.half, []
        for wi in w:
            size = usable * wi / sum(w)
            out.append((pos, pos + size))
            pos += size + road
        return out

    ents, block = [], 0
    for y0, y1 in spans(rows):
        for x0, x1 in spans(cols):
            block += 1
            for strip in split_quad([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], rng.randint(lo, hi), rng, jitter, "x"):
                for q in (split_quad(strip, 2, rng, jitter, "y") if rng.random() < split_prob else [strip]):
                    ents.append(entity({"main": poly(q)}, block=block, area_m2=round(quad_area(q), 1)))
    return ents


def gen_partition_areas(c):
    """Recursively split the scene window into nested areas, e.g. splits [3, 4] -> 3 regions x 4 sub-areas."""
    p, rng, h = c.params, c.rng, c.half
    axis, jitter = p.get("first_axis", "x"), float(p.get("jitter_m", 0))
    cells = [([(-h, -h), (h, -h), (h, h), (-h, h)], [])]
    for n in p["splits"]:
        cells = [(sq, path + [k + 1]) for quad, path in cells
                 for k, sq in enumerate(split_quad(quad, n, rng, jitter, axis))]
        axis = "y" if axis == "x" else "x"
    return [entity({"main": poly(q)}, path=".".join(map(str, path)),
                   **{f"level{i + 1}": v for i, v in enumerate(path)}) for q, path in cells]


def gen_scatter_points(c):
    """Gaussian clusters of points inside the scene window."""
    p, rng, h = c.params, c.rng, c.half
    count, k = int(p["count"]), int(p.get("clusters", 4))
    spread = float(p.get("spread_m", c.scene.extent * 0.06))
    margin, min_sep = float(p.get("margin_m", spread)), float(p.get("min_separation_m", 0))
    centers = [(rng.uniform(-h + margin, h - margin), rng.uniform(-h + margin, h - margin)) for _ in range(k)]
    pts, tries = [], 0
    while len(pts) < count:
        tries += 1
        if tries > count * 500:
            raise SpecError("scatter_points: cannot place points; reduce min_separation_m or count")
        ci = rng.randrange(k)
        x, y = rng.gauss(centers[ci][0], spread), rng.gauss(centers[ci][1], spread)
        if abs(x) < h - 1 and abs(y) < h - 1 and all(math.hypot(x - a, y - b) >= min_sep for a, b, _ in pts):
            pts.append((x, y, ci + 1))
    return [entity({"main": point(x, y)}, cluster=ci) for x, y, ci in pts]


def gen_rows(c):
    """Plain records without geometry (lookup tables)."""
    return [entity() for _ in range(int(c.params["count"]))]


def clip_to_box(prev, cur, half):
    t = 1.0
    for k in (0, 1):
        if abs(cur[k]) > half:
            lim = half if cur[k] > 0 else -half
            t = min(t, (lim - prev[k]) / (cur[k] - prev[k]))
    return tuple(prev[k] + (cur[k] - prev[k]) * t for k in range(3))


def gen_flight_tracks(c):
    """Airport-centred 3D tracks: departures, arrivals and overflights (LineString Z, 1 km vertex spacing)."""
    p, rng, half, sc = c.params, c.rng, c.half, c.scene
    elev, hdg0 = float(p.get("elevation_m", 0)), float(p["runway_heading_deg"])
    dep0, arr0 = p["departure_start_m"], p["arrival_touchdown_m"]
    levels = p.get("cruise_levels_m", [10668])
    inside = lambda x, y: abs(x) <= half and abs(y) <= half
    bearing = lambda x1, y1, x2, y2: math.degrees(math.atan2(x2 - x1, y2 - y1)) % 360
    advance = lambda x, y, h, d: (x + d * math.sin(math.radians(h)), y + d * math.cos(math.radians(h)))

    def climb(d_km, cruise):
        return min(elev + d_km * 80 if d_km <= 35 else elev + 35 * 80 + (d_km - 35) * 50, cruise)

    def descent(d_km, cruise):
        if d_km <= 18:
            alt = elev + d_km * 52.4                      # ~3 degree final glide path
        elif d_km <= 30:
            alt = elev + 18 * 52.4 + (d_km - 18) * 10     # shallow intermediate segment
        else:
            alt = elev + 18 * 52.4 + 120 + (d_km - 30) * 58
        return min(alt, cruise)

    def fly(start, heading, ground_km, straight_km, target, profile, cruise, turn_rate):
        x, y = start
        pts, d = [(x, y, elev)], 0.0
        for _ in range(ground_km):
            x, y = advance(x, y, heading, 1000)
            pts.append((x, y, elev))
        while d < 800:
            if d >= straight_km:
                diff = (bearing(x, y, *target) - heading + 540) % 360 - 180
                heading = (heading + max(-turn_rate, min(turn_rate, diff))) % 360
            x, y = advance(x, y, heading, 1000)
            d += 1.0
            cur = (x, y, round(profile(d, cruise), 1))
            if not inside(x, y):
                pts.append(clip_to_box(pts[-1], cur, half))
                break
            pts.append(cur)
        return pts

    def line(pts):
        g = ogr.Geometry(ogr.wkbLineString25D)
        for x, y, z in pts:
            g.AddPoint(x, y, z)
        return g

    ents = []
    for f in p.get("departures", []):
        tgt = sc.to_local(f["to"]["lon"], f["to"]["lat"])
        pts = fly(dep0, hdg0, 2, rng.uniform(5, 10), tgt, climb, rng.choice(levels), rng.uniform(5, 8))
        ents.append(entity({"main": line(pts)}, id=f["id"], kind="departure"))
    for f in p.get("arrivals", []):
        tgt = sc.to_local(f["from"]["lon"], f["from"]["lat"])
        pts = fly(arr0, (hdg0 + 180) % 360, 0, rng.uniform(14, 20), tgt, descent, rng.choice(levels), rng.uniform(5, 8))
        ents.append(entity({"main": line(pts[::-1])}, id=f["id"], kind="arrival"))
    for f in p.get("overflights", []):
        side = rng.choice("NSEW")
        u = rng.uniform(-half * 0.8, half * 0.8)
        x, y = {"N": (u, half), "S": (u, -half), "E": (half, u), "W": (-half, u)}[side]
        aim = (rng.uniform(-0.3, 0.3) * half, rng.uniform(-0.3, 0.3) * half)
        h = bearing(x, y, *aim)
        alt, pts = float(f["alt_m"]), [(x, y, float(f["alt_m"]))]
        for _ in range(2000):
            nx, ny = advance(pts[-1][0], pts[-1][1], h, 1000)
            if not inside(nx, ny):
                pts.append(clip_to_box(pts[-1], (nx, ny, alt), half))
                break
            pts.append((nx, ny, alt))
        ents.append(entity({"main": line(pts)}, id=f["id"], kind="overflight"))
    return ents


GENERATORS = {"block_subdivision": gen_block_subdivision, "partition_areas": gen_partition_areas,
              "scatter_points": gen_scatter_points, "flight_tracks": gen_flight_tracks, "rows": gen_rows}


# ----------------------------------------------------------------------------- derivations between geometries

def _first_point(g, last=False):
    paths = list(iter_paths(g))
    pt = (paths[-1][-1] if last else paths[0][0])
    out = ogr.Geometry(ogr.wkbPoint)
    if len(pt) == 3:
        out.AddPoint(*pt)
    else:
        out.AddPoint_2D(*pt)
    return out


DERIVES = {
    "centroid": (lambda g: g.Centroid(), ogr.wkbPoint),
    "point_on_surface": (lambda g: g.PointOnSurface(), ogr.wkbPoint),
    "start_point": (lambda g: _first_point(g), ogr.wkbPoint),
    "end_point": (lambda g: _first_point(g, last=True), ogr.wkbPoint),
}


def fit_dims(g, dims):
    if dims == 2:
        g.FlattenTo2D()
    elif not g.Is3D():
        g.Set3D(True)
    return g


def promote(g, want):
    have = ogr.GT_Flatten(g.GetGeometryType())
    if have == want:
        return g
    if PROMOTE.get(have) == want:
        m = ogr.Geometry(want)
        m.AddGeometry(g)
        return m
    raise SpecError(f"generated {ogr.GeometryTypeToName(have)} cannot be used as {ogr.GeometryTypeToName(want)}")


def make_geom(local_g, opts, scene):
    g = promote(local_g.Clone(), opts["wkb"])
    if opts["geography"]:
        g.Segmentize(scene.max_segment_m * 1.001)
    g.Transform(scene.ct_to(opts["crs"]))
    return fit_dims(g, opts["dims"])


# ----------------------------------------------------------------------------- attribute rules

def to_date(v):
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v))


AUTO_RULES = {"string": lambda n: {"type": "pattern", "pattern": n + "-{seq:04d}"},
              "integer": lambda n: {"type": "int_range", "range": [1, 100]},
              "number": lambda n: {"type": "float_range", "range": [0, 100], "decimals": 2},
              "boolean": lambda n: {"type": "boolean"},
              "date": lambda n: {"type": "date_range", "range": ["2026-01-01", "2026-12-31"]},
              "timestamp": lambda n: {"type": "date_range", "range": ["2026-01-01", "2026-12-31"]}}
ATTR_TYPES = {"constant", "choice", "from_list", "pattern", "int_range", "float_range", "date_range", "boolean",
              "random_string", "entity_field", "lookup_within"}


def attr_value(rule, env):
    rng, i = env["rng"], env["i"]
    t = rule["type"]
    if rule.get("null_prob") and rng.random() < rule["null_prob"]:
        return None
    if t == "constant":
        return rule["value"]
    if t == "choice":
        return rng.choices(rule["values"], weights=rule.get("weights"))[0]
    if t == "from_list":
        return rule["values"][i % len(rule["values"])]
    if t == "pattern":
        seq = rule.get("start", 1) + rule.get("step", 1) * i
        return rule["pattern"].format(**{**env["fields"], **env["values"], "seq": seq, "i": i})
    if t == "int_range":
        return rng.randint(*rule["range"])
    if t == "float_range":
        return round(rng.uniform(*rule["range"]), rule.get("decimals", 2))
    if t == "date_range":
        a, b = to_date(rule["range"][0]), to_date(rule["range"][1])
        return (a + dt.timedelta(days=rng.randint(0, (b - a).days))).isoformat()
    if t == "boolean":
        return int(rng.random() < rule.get("p", 0.5))
    if t == "random_string":
        return "".join(rng.choices(rule.get("alphabet", string.ascii_uppercase + string.digits), k=rule.get("length", 6)))
    if t == "entity_field":
        return env["fields"][rule["field"]]
    if t == "lookup_within":
        pt = env["geoms"][rule["of"]]
        for rec in env["built"][rule["table"]]["records"]:
            if rec["geoms"][rule["geometry"]].Contains(pt):
                return rec["values"][rule["field"]]
        return None
    raise SpecError(f"unknown attribute type {t!r}")


# ----------------------------------------------------------------------------- spec validation against contract

def check_spec(spec, contract, tables):
    errs, warns = [], []
    if spec.get("contract") != contract.get("id"):
        errs.append(f"spec.contract {spec.get('contract')!r} != contract id {contract.get('id')!r}")
    sc = spec.get("scene") or {}
    for k in ("center", "extent_m"):
        if k not in sc:
            errs.append(f"scene.{k} is missing")
    sp_tables = spec.get("tables") or {}
    errs += [f"contract table '{t}' has no entry in spec.tables" for t in tables if t not in sp_tables]
    errs += [f"spec.tables.{t} is not in the contract" for t in sp_tables if t not in tables]
    seen = []
    for tname, ts in sp_tables.items():
        if tname not in tables:
            continue
        props = tables[tname]["props"]
        geo = {n: p for n, p in props.items() if is_geo(p)}
        if ts.get("generator") not in GENERATORS:
            errs.append(f"{tname}: unknown generator {ts.get('generator')!r} (have {sorted(GENERATORS)})")
        rules = ts.get("geometry") or {}
        for n, p in geo.items():
            if n not in rules:
                errs.append(f"{tname}.{n}: geometry property has no rule in spec (every geometry must be shown)")
                continue
            try:
                opts = geo_opts(p)
            except SpecError as e:
                errs.append(f"{tname}.{e}")
                continue
            r = rules[n]
            if "derive" in r:
                src = r.get("of")
                if r["derive"] not in DERIVES:
                    errs.append(f"{tname}.{n}: unknown derive {r['derive']!r} (have {sorted(DERIVES)})")
                elif src not in geo or src == n or "derive" in (rules.get(src) or {}):
                    errs.append(f"{tname}.{n}: 'of' must name another entity-sourced geometry property")
                elif DERIVES[r["derive"]][1] != opts["wkb"]:
                    errs.append(f"{tname}.{n}: derive {r['derive']} yields Point but subType is {opts['subtype']}")
                elif r["derive"] in ("start_point", "end_point") and "line" not in geo[src].get(
                        "logicalTypeOptions", {}).get("subType", "").lower():
                    errs.append(f"{tname}.{n}: {r['derive']} needs a line geometry as 'of'")
            elif r.get("from") != "entity":
                errs.append(f"{tname}.{n}: rule needs 'from: entity' or 'derive'")
            area = make_srs(opts["crs"]).GetAreaOfUse()
            if area and not (area.west_lon_degree <= sc.get("center", {}).get("lon", 0) <= area.east_lon_degree
                             and area.south_lat_degree <= sc.get("center", {}).get("lat", 0) <= area.north_lat_degree):
                warns.append(f"{tname}.{n}: scene.center is outside the area of use of {opts['crs']}")
        errs += [f"{tname}.{n}: not a geometry property in the contract" for n in rules if n not in geo]
        attrs = ts.get("attributes") or {}
        for n, r in attrs.items():
            if n not in props or n in geo:
                errs.append(f"{tname}.{n}: not a non-geometry property in the contract")
            elif r.get("type") not in ATTR_TYPES:
                errs.append(f"{tname}.{n}: unknown attribute type {r.get('type')!r}")
            elif r["type"] == "lookup_within" and r.get("table") not in seen:
                errs.append(f"{tname}.{n}: lookup_within table must be listed earlier in spec.tables")
            elif r.get("null_prob") and props[n].get("required"):
                errs.append(f"{tname}.{n}: null_prob on a required property")
        warns += [f"{tname}.{n}: no attribute rule; using a generic default" for n, p in props.items()
                  if n not in geo and n not in attrs]
        seen.append(tname)
    return errs, warns


# ----------------------------------------------------------------------------- generation

def build(spec, tables, scene):
    seed = spec.get("seed", 0)
    built = {}
    for tname, ts in spec["tables"].items():
        T = tables[tname]
        rng = random.Random(f"{seed}:{tname}")
        ents = GENERATORS[ts["generator"]](Ctx(rng, scene, ts.get("params"), tname))
        geo = {n: p for n, p in T["props"].items() if is_geo(p)}
        rules = ts.get("geometry") or {}
        attrs = dict(ts.get("attributes") or {})
        for n, p in T["props"].items():
            if n not in geo and n not in attrs:
                attrs[n] = AUTO_RULES.get(p.get("logicalType"), AUTO_RULES["string"])(n)
        records = []
        for i, ent in enumerate(ents):
            geoms = {}
            for n, r in rules.items():
                if r.get("from") == "entity":
                    src = ent["geoms"].get(r.get("geom", "main"))
                    if src is None:
                        raise SpecError(f"{tname}.{n}: generator produced no geometry {r.get('geom', 'main')!r}")
                    geoms[n] = make_geom(src, geo_opts(geo[n]), scene)
            for n, r in rules.items():
                if "derive" in r:
                    geoms[n] = fit_dims(DERIVES[r["derive"]][0](geoms[r["of"]]), geo_opts(geo[n])["dims"])
            values = {}
            for n, r in attrs.items():
                values[n] = attr_value(r, {"rng": rng, "i": i, "fields": ent["fields"], "values": values,
                                           "geoms": geoms, "built": built})
            records.append({"geoms": geoms, "values": values})
        built[tname] = {"records": records}
    return built


# ----------------------------------------------------------------------------- output

def layer_name(T, prop=None):
    return f"{T['layer']}__{prop}" if prop else T["layer"]


def write_gpkg(path, contract, spec, tables, built, spec_hash):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    note = "Synthetic preview data - generated from the data contract, not real data."
    meta = {"SYNTHETIC": "YES", "CONTRACT_ID": str(contract.get("id")), "SPEC_SHA256": spec_hash,
            "GENERATOR": f"synth_preview.py {VERSION}"}
    for tname in spec["tables"]:
        T, recs = tables[tname], built[tname]["records"]
        geo = [n for n, p in T["props"].items() if is_geo(p)]
        targets = [(layer_name(T, g), g) for g in geo] or [(layer_name(T), None)]
        for lname, g in targets:
            if g:
                o = geo_opts(T["props"][g])
                gtype = ogr.GT_SetZ(o["wkb"]) if o["dims"] == 3 else o["wkb"]
                lyr = ds.CreateLayer(lname, make_srs(o["crs"]), gtype, options=[
                    "FID=fid", "GEOMETRY_NAME=geom", f"GEOMETRY_NULLABLE={'NO' if o['required'] else 'YES'}",
                    f"DESCRIPTION={note} {T['props'][g].get('description', '')}".strip()])
            else:
                lyr = ds.CreateLayer(lname, None, ogr.wkbNone, options=["FID=fid", f"DESCRIPTION={note} {T['description']}"])
            for k, v in meta.items():
                lyr.SetMetadataItem(k, v)
            for n, p in T["props"].items():
                if is_geo(p):
                    continue
                fd = ogr.FieldDefn(n, FIELD_TYPES.get(p.get("logicalType"), ogr.OFTString))
                if p.get("logicalType") == "boolean":
                    fd.SetSubType(ogr.OFSTBoolean)
                fd.SetNullable(not p.get("required"))
                fd.SetUnique(bool(p.get("primaryKey")))
                lyr.CreateField(fd)
            ds.StartTransaction()
            for rec in recs:
                f = ogr.Feature(lyr.GetLayerDefn())
                for n, v in rec["values"].items():
                    if v is not None:
                        f.SetField(n, v)
                if g:
                    f.SetGeometry(rec["geoms"][g])
                lyr.CreateFeature(f)
            ds.CommitTransaction()
    ds = None


def export_web(gpkg, outdir, stem, layers):
    os.makedirs(outdir, exist_ok=True)
    files = []
    for name in layers:
        dst = os.path.join(outdir, f"{stem}__{name}.geojson")
        if os.path.exists(dst):
            os.remove(dst)
        gdal.VectorTranslate(dst, gpkg, format="GeoJSON", layers=[name], dstSRS="EPSG:4326",
                             layerCreationOptions=["RFC7946=YES", "COORDINATE_PRECISION=6"])
        files.append(dst)
    return files


# ----------------------------------------------------------------------------- verification (reads the file back)

def seg_len(a, b, srs):
    if srs.IsGeographic():
        ln = ogr.Geometry(ogr.wkbLineString)
        ln.AssignSpatialReference(srs)
        ln.AddPoint_2D(a[0], a[1])
        ln.AddPoint_2D(b[0], b[1])
        return ln.GeodesicLength()
    return math.hypot(b[0] - a[0], b[1] - a[1])


def verify(path, contract, spec, tables, scene):
    res = []
    ok = lambda cond, msg: res.append(("PASS" if cond else "FAIL", msg))
    ds = ogr.Open(path)
    ok(all(ds.GetLayer(i).GetMetadataItem("SYNTHETIC") == "YES" for i in range(ds.GetLayerCount())),
       "every layer is marked SYNTHETIC=YES in the file's own metadata")
    expect_layers = 0
    for tname in spec["tables"]:
        T = tables[tname]
        geo = {n: geo_opts(p) for n, p in T["props"].items() if is_geo(p)}
        expect_layers += len(geo) or 1
        names = [layer_name(T, g) for g in geo] or [layer_name(T)]
        lyrs = {n: ds.GetLayerByName(nm) for n, nm in zip(list(geo) or [None], names)}
        ok(all(lyrs.values()), f"{tname}: layers present {names}")
        if not all(lyrs.values()):
            continue
        counts = {lyr.GetFeatureCount() for lyr in lyrs.values()}
        n = counts.pop() if len(counts) == 1 else -1
        ok(n >= 0, f"{tname}: all layers have the same number of records")
        ok(MIN_RECORDS <= n <= MAX_RECORDS, f"{tname}: {n} records (allowed {MIN_RECORDS}-{MAX_RECORDS})")
        first = next(iter(lyrs.values()))
        for pn, p in T["props"].items():
            if is_geo(p):
                continue
            vals = [f.GetField(pn) for f in first]
            first.ResetReading()
            if p.get("required"):
                ok(all(v is not None for v in vals), f"{tname}.{pn}: required, no nulls")
            if p.get("primaryKey"):
                ok(len(set(vals)) == len(vals), f"{tname}.{pn}: primary key is unique")
        geoms = {}
        for gn, o in geo.items():
            lyr = lyrs[gn]
            want = ogr.GT_SetZ(o["wkb"]) if o["dims"] == 3 else o["wkb"]
            ok(lyr.GetGeomType() == want, f"{tname}.{gn}: geometry type {ogr.GeometryTypeToName(want)}")
            srs = lyr.GetSpatialRef()
            code = f"{srs.GetAuthorityName(None)}:{srs.GetAuthorityCode(None)}" if srs else "none"
            ok(code.upper() == o["crs"].upper(), f"{tname}.{gn}: CRS {o['crs']} (file has {code})")
            geoms[gn] = {f.GetFID(): f.GetGeometryRef().Clone() for f in lyr}
            lyr.ResetReading()
            gs = list(geoms[gn].values())
            ok(all(g.IsValid() and not g.IsEmpty() for g in gs), f"{tname}.{gn}: all geometries valid and non-empty")
            half, back = scene.half + 1.0, scene.ct_from(o["crs"])
            inwin = True
            for g in gs:
                b = g.Clone()
                b.Transform(back)
                e = b.GetEnvelope()
                inwin &= e[0] >= -half and e[1] <= half and e[2] >= -half and e[3] <= half
            ok(inwin, f"{tname}.{gn}: every vertex lies inside the {scene.extent / 1000:g} km scene window (no outliers)")
            if o["geography"] and o["wkb"] != ogr.wkbPoint:
                longest = max(seg_len(a, b, srs) for g in gs for path in iter_paths(g) for a, b in zip(path, path[1:]))
                ok(longest <= scene.max_segment_m * 1.02, f"{tname}.{gn}: geography densified (longest segment {longest:.0f} m)")
        for gn, r in (spec["tables"][tname].get("geometry") or {}).items():
            if "derive" in r:
                fn = DERIVES[r["derive"]][0]
                bad = 0
                for fid, g in geoms[gn].items():
                    exp = fn(geoms[r["of"]][fid])
                    bad += g.Distance(exp) > 1e-9
                ok(bad == 0, f"{tname}.{gn} = {r['derive']}({r['of']}) for every record")
    ok(ds.GetLayerCount() == expect_layers, f"file has {ds.GetLayerCount()} layers (expected {expect_layers})")
    return res


# ----------------------------------------------------------------------------- main

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Create a validated synthetic preview from a data contract + scene spec")
    ap.add_argument("--contract", required=True)
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out", default="out")
    ap.add_argument("--size", type=int, default=400, help="PNG width/height in pixels")
    ap.add_argument("--no-web", action="store_true", help="skip the WGS84 GeoJSON export")
    args = ap.parse_args()

    contract, spec = load_yaml(args.contract), load_yaml(args.spec)
    tables = parse_contract(contract)
    errs, warns = check_spec(spec, contract, tables)
    for w in warns:
        print("WARN", w)
    if errs:
        for e in errs:
            print("ERROR", e)
        sys.exit(2)

    scene = Scene(spec["scene"])
    stem = f"{contract['id']}_preview"
    os.makedirs(args.out, exist_ok=True)
    gpkg = os.path.join(args.out, stem + ".gpkg")
    with open(args.spec, "rb") as f:
        spec_hash = hashlib.sha256(f.read()).hexdigest()

    try:
        built = build(spec, tables, scene)
    except SpecError as e:
        print("ERROR", e)
        sys.exit(2)
    write_gpkg(gpkg, contract, spec, tables, built, spec_hash)
    results = verify(gpkg, contract, spec, tables, scene)

    files = [gpkg]
    gds = ogr.Open(gpkg)
    spatial_names = [l.GetName() for l in gds if l.GetGeomType() != ogr.wkbNone]
    gds = None
    if not args.no_web:
        files += export_web(gpkg, os.path.join(args.out, "web"), stem, spatial_names)

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import render_gpkg_preview as rgp
    png = os.path.join(args.out, stem + ".png")
    rgp.render(rgp.read_layers(gpkg), png, args.size, 0.05, len(spatial_names) > 1, "white",
               spec.get("label", "Synthetic preview"), rgp.is_geographic(gpkg))
    files.append(png)

    for status, msg in results:
        print(f"{status}  {msg}")
    failed = [m for s, m in results if s == "FAIL"]
    report = {"contract": contract["id"], "generator": f"synth_preview.py {VERSION}", "spec_sha256": spec_hash,
              "seed": spec.get("seed"), "warnings": warns, "checks": [{"status": s, "check": m} for s, m in results],
              "records": {t: len(b["records"]) for t, b in built.items()},
              "files": [os.path.basename(f) for f in files]}
    with open(os.path.join(args.out, stem + ".report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed; wrote {len(files)} files to {args.out}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
