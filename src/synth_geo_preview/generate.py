"""Synthetic data preview for an ODCS data contract (prototype).

    uv run generate --contract contracts/x.yaml [--out out]

The AI reads the data contract and writes a small *scene spec* (YAML) and a *generator module* (Python) with one
function per table, tailored to the contract. This toolkit runs the functions and turns the result into a
deterministic, validated preview:

    <out>/<contract-id>/preview.gpkg            one layer per geometry property (+ plain tables)
    <out>/<contract-id>/preview.png             400x400 render of every geometry layer
    <out>/<contract-id>/web/preview__*.geojson  WGS84 lon/lat copy of each layer for web maps
    <out>/<contract-id>/contract.yaml           copy of the data contract
    <out>/<contract-id>/spec.scene.yaml         scene spec used to generate the preview
    <out>/<contract-id>/generator.py            table generator functions used to generate the preview
    <out>/<contract-id>/report.json             validation results

Format reference: see examples/scene-spec.reference.yaml and examples/generator.reference.py. The active files are
read from <out>/<contract-id>/. Generator functions work in a local metric frame centred on scene.center
(azimuthal-equidistant, x = east, y = north, metres) and their geometries are projected into each column's CRS from
the contract.
"""

import argparse
import datetime as dt
import functools
import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import math
import os
import random
import shutil
import string
import sys
import traceback

import numpy as np
import pyogrio
import shapely
import yaml
from pyproj import CRS, Transformer

from . import render as rgp

pyogrio.set_gdal_config_options(
    {"GDAL_PAM_ENABLED": "NO"}
)  # keep metadata inside the .gpkg, never in .aux.xml

VERSION = importlib.metadata.version("synth-geo-preview")
MIN_RECORDS, MAX_RECORDS = 10, 100

SUBTYPES = {
    n.lower(): n
    for n in (
        "Point",
        "LineString",
        "Polygon",
        "MultiPoint",
        "MultiLineString",
        "MultiPolygon",
        "GeometryCollection",
    )
}
PROMOTE = {
    "Point": shapely.MultiPoint,
    "LineString": shapely.MultiLineString,
    "Polygon": shapely.MultiPolygon,
}
FIELD_DTYPES = {
    "string": object,
    "integer": np.int64,
    "number": np.float64,
    "decimal": np.float64,
    "float": np.float64,
    "double": np.float64,
    "date": "datetime64[D]",
    "timestamp": "datetime64[s]",
    "boolean": bool,
}
NULL_FILL = {
    object: None,
    np.int64: 0,
    np.float64: 0.0,
    "datetime64[D]": "1970-01-01",
    "datetime64[s]": "1970-01-01T00:00:00",
    bool: False,
}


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
    dims = int(o.get("dimensions", 2))
    name = SUBTYPES[sub.lower()]
    return {
        "type": name,
        "gpkg_type": name + (" Z" if dims == 3 else ""),
        "subtype": sub,
        "crs": o.get("crs", "EPSG:4326"),
        "dims": dims,
        "geography": prop["logicalType"] == "geography",
        "required": bool(prop.get("required")),
    }


def parse_contract(contract):
    tables = {}
    for t in contract.get("schema", []):
        props = t.get("properties", [])
        tables[t["name"]] = {
            "name": t["name"],
            "layer": t.get("physicalName", t["name"]),
            "description": t.get("description", ""),
            "props": {p["name"]: p for p in props},
        }
    return tables


# ----------------------------------------------------------------------------- scene / geometry helpers


class Scene:
    def __init__(self, d):
        self.lon, self.lat = float(d["center"]["lon"]), float(d["center"]["lat"])
        self.extent = float(d["extent_m"])
        self.half = self.extent / 2
        self.max_segment_m = float(d.get("geography_max_segment_m", 1000))
        self.aeqd = CRS.from_proj4(
            f"+proj=aeqd +lat_0={self.lat} +lon_0={self.lon} +x_0=0 +y_0=0 "
            "+datum=WGS84 +units=m +no_defs"
        )
        self._cts = {}

    def _ct(self, src, dst):
        key = (str(src), str(dst))
        if key not in self._cts:
            self._cts[key] = Transformer.from_crs(src, dst, always_xy=True)
        return self._cts[key]

    def ct_to(self, code):
        return self._ct(self.aeqd, code)

    def ct_from(self, code):
        return self._ct(code, self.aeqd)

    def to_local(self, lon, lat):
        return self.ct_from("EPSG:4326").transform(lon, lat)


def poly(quad):
    return shapely.Polygon(quad)


def point(x, y):
    return shapely.Point(x, y)


def iter_paths(g):
    t = g.geom_type
    if t == "Point":
        yield list(g.coords)
    elif t in ("LineString", "LinearRing"):
        yield list(g.coords)
    elif t == "Polygon":
        yield list(g.exterior.coords)
        for ring in g.interiors:
            yield list(ring.coords)
    else:
        for part in g.geoms:
            yield from iter_paths(part)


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


FRACTAL_AMPLITUDE = (
    0.06  # largest allowed wiggle (std) relative to the local cell thickness
)
MAX_FRACTAL_DIMENSION = 1.2  # midpoint displacement cannot stay free of self-intersections beyond roughly this
SPIKE_CAP = 0.35  # a midpoint never moves more than this fraction of its segment length
CURVE_ATTEMPTS = 60


def midpoint_level(pts, rho, rng, amp_m=math.inf):
    """One round of midpoint displacement: every midpoint moves sideways by ~N(0, (rho * segment length)^2)."""
    new = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        ex, ey = b[0] - a[0], b[1] - a[1]
        n = math.hypot(ex, ey)
        d = max(-SPIKE_CAP * n, min(SPIKE_CAP * n, rng.gauss(0, min(rho * n, amp_m))))
        new += [((a[0] + b[0]) / 2 - ey / n * d, (a[1] + b[1]) / 2 + ex / n * d), b]
    return new


def simple_curve(p, q, rho, levels, rng, amp_m=math.inf):
    """Midpoint-displaced curve that does not cross itself (redrawn until it does not; None if that never happens)."""
    for _ in range(CURVE_ATTEMPTS):
        pts = [p, q]
        for _ in range(levels):
            pts = midpoint_level(pts, rho, rng, amp_m)
        if shapely.LineString(pts).is_simple:
            return pts
    return None


@functools.lru_cache(maxsize=None)
def rho_for_dimension(dimension):
    """Relative displacement rho whose curves have fractal dimension D.

    D is the slope of log2(curve length) per level: each level multiplies the length by about 2^(D - 1). Found by
    bisection on simulated curves (deterministic seeds), because the caps make a closed form inaccurate. A rho for
    which curves cannot be drawn without self-intersections counts as too rough.
    """

    def slope(rho):
        rng, total = random.Random(0), 0.0
        for _ in range(16):
            lengths = []
            for levels in (4, 8):
                pts = simple_curve((0.0, 0.0), (1.0, 0.0), rho, levels, rng)
                if pts is None:
                    return math.inf
                lengths.append(sum(math.dist(a, b) for a, b in zip(pts, pts[1:])))
            total += (math.log2(lengths[1]) - math.log2(lengths[0])) / 4
        return total / 16

    lo, hi = 0.0, 1.5
    for _ in range(12):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if slope(mid) < dimension - 1 else (lo, mid)
    return (lo + hi) / 2


def fractal_curve(p, q, dimension, amp_m, rng, spacing, half):
    """Fractal border from p to q with fractal dimension `dimension` (the divider/Richardson dimension).

    Wiggles at the coarsest levels are limited to amp_m so that a border stays between its two regions.
    """
    levels = min(9, max(1, math.ceil(math.log2(max(math.dist(p, q) / spacing, 2)))))
    for _ in range(CURVE_ATTEMPTS):
        pts = simple_curve(p, q, rho_for_dimension(dimension), levels, rng, amp_m)
        if pts is None:
            break
        pts = taper_ends(pts, p, q)
        if shapely.LineString(pts).is_simple:
            return pts
    return [p, q]


def taper_ends(pts, p, q, frac=0.12):
    """Fade the wiggles out near both ends so curves meeting at a junction do not cross each other."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    n2 = dx * dx + dy * dy
    out = [pts[0]]
    for x, y in pts[1:-1]:
        t = ((x - p[0]) * dx + (y - p[1]) * dy) / n2
        w = max(0.0, min(1.0, t / frac, (1 - t) / frac))
        bx, by = p[0] + t * dx, p[1] + t * dy
        out.append((bx + (x - bx) * w, by + (y - by) * w))
    return out + [pts[-1]]


def roughen_tiling(quads, dimension, rng, spacing, half):
    """Turn a tiling of straight-sided quads into polygons with fractal borders.

    Each border between two neighbours is replaced once by one curve that both use, so the tiling stays free of
    gaps and overlaps. Edges on the scene window stay straight.
    """
    if not 1.0 <= dimension <= MAX_FRACTAL_DIMENSION:
        raise SpecError(
            f"fractal dimension {dimension} must be between 1.0 (straight) and {MAX_FRACTAL_DIMENSION}"
        )
    key = lambda p: (round(p[0], 6), round(p[1], 6))
    pos = {}
    for q in quads:
        for p in q:
            pos.setdefault(key(p), p)
    rings = (
        []
    )  # corner keys per quad, including vertices of neighbours that touch the edge (T-junctions)
    for q in quads:
        ring = []
        for p, r in zip(q, q[1:] + q[:1]):
            dx, dy = r[0] - p[0], r[1] - p[1]
            n2 = dx * dx + dy * dy
            on = []
            for k, v in pos.items():
                t = ((v[0] - p[0]) * dx + (v[1] - p[1]) * dy) / n2
                if (
                    0 < t < 1
                    and abs((v[0] - p[0]) * dy - (v[1] - p[1]) * dx) / math.sqrt(n2)
                    < 1e-6
                    and k not in (key(p), key(r))
                ):
                    on.append((t, k))
            ring += [key(p)] + [k for _, k in sorted(on)]
        rings.append(ring)
    thickness = [
        4
        * abs(quad_area_of(q))
        / sum(math.dist(a, b) for a, b in zip(q, q[1:] + q[:1]))
        for q in quads
    ]
    edges = {}
    for i, ring in enumerate(rings):
        for a, b in zip(ring, ring[1:] + ring[:1]):
            edges.setdefault(tuple(sorted((a, b))), []).append(i)
    shared = sorted(e for e, cells in edges.items() if len(cells) == 2)

    def draw(e, scale=1.0):
        ca, cb = edges[e]
        amp = (
            FRACTAL_AMPLITUDE
            * scale
            * min(math.dist(pos[e[0]], pos[e[1]]), thickness[ca], thickness[cb])
        )
        return fractal_curve(pos[e[0]], pos[e[1]], dimension, amp, rng, spacing, half)

    def build(curves):
        polys = []
        for ring in rings:
            pts = []
            for a, b in zip(ring, ring[1:] + ring[:1]):
                e = tuple(sorted((a, b)))
                if e in curves:
                    pts += (curves[e] if a == e[0] else curves[e][::-1])[:-1]
                else:
                    pts.append(pos[a])
            polys.append(shapely.Polygon(pts))
        return polys

    curves = {e: draw(e) for e in shared}
    for attempt in range(
        40
    ):  # redraw the borders of invalid polygons; calmer ones as the attempts run out
        polys = build(curves)
        bad = {i for i, g in enumerate(polys) if not g.is_valid}
        if not bad:
            break
        for e in shared:
            if set(edges[e]) & bad:
                curves[e] = (
                    draw(e, 1.0 if attempt < 20 else 0.5)
                    if attempt < 35
                    else [pos[e[0]], pos[e[1]]]
                )
    return polys


def quad_area_of(q):
    return 0.5 * sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(q, q[1:] + q[:1]))


def entity(geoms=None, **fields):
    """One record from a generator: {geometry key: local-frame shapely geometry} plus fields for entity_field."""
    return {"geoms": geoms or {}, "fields": fields}


# ----------------------------------------------------------------------------- helpers for generator functions


class Ctx:
    """Argument of every generator function.

    rng: seeded random.Random (the only randomness to use), scene: Scene, half: scene.half, params: spec params,
    table: table name, crs: CRS of the table's first entity-sourced geometry column (None without geometry).
    """

    def __init__(self, rng, scene, params, table, crs=None):
        self.rng, self.scene, self.params, self.table, self.crs = (
            rng,
            scene,
            params or {},
            table,
            crs,
        )
        self.half = scene.half


def place_clustered_points(
    c, count, centers, spread, min_sep, generator, cluster_ids=None
):
    """Place points around supplied metric-frame centers, enforcing bounds and separation."""
    h, rng = c.half, c.rng
    pts, tries = [], 0
    for i in range(count):
        while tries < count * 500:
            tries += 1
            ci = (
                cluster_ids[i]
                if cluster_ids is not None
                else rng.randrange(len(centers))
            )
            x, y = rng.gauss(centers[ci][0], spread), rng.gauss(centers[ci][1], spread)
            if (
                abs(x) < h - 1
                and abs(y) < h - 1
                and all(math.hypot(x - a, y - b) >= min_sep for a, b, _ in pts)
            ):
                pts.append((x, y, ci + 1))
                break
        else:
            raise SpecError(
                f"{generator}: cannot place points; reduce min_separation_m or count"
            )
    return pts


def clip_to_box(prev, cur, half):
    """Cut the 3D segment prev -> cur where it leaves the scene window."""
    t = 1.0
    for k in (0, 1):
        if abs(cur[k]) > half:
            lim = half if cur[k] > 0 else -half
            t = min(t, (lim - prev[k]) / (cur[k] - prev[k]))
    return tuple(prev[k] + (cur[k] - prev[k]) * t for k in range(3))


def load_generators(path):
    """Import a bundle's AI-written generator module; it runs as trusted local code in this process."""
    mod_spec = importlib.util.spec_from_file_location("bundle_generator", path)
    module = importlib.util.module_from_spec(mod_spec)
    mod_spec.loader.exec_module(module)
    return module


# ----------------------------------------------------------------------------- derivations between geometries


def _first_point(g, last=False):
    paths = list(iter_paths(g))
    return shapely.Point(paths[-1][-1] if last else paths[0][0])


DERIVES = {
    "centroid": (shapely.centroid, "Point"),
    "point_on_surface": (shapely.point_on_surface, "Point"),
    "start_point": (lambda g: _first_point(g), "Point"),
    "end_point": (lambda g: _first_point(g, last=True), "Point"),
}


def fit_dims(g, dims):
    if dims == 2:
        return shapely.force_2d(g)
    return g if g.has_z else shapely.force_3d(g)


def promote(g, want):
    have = g.geom_type
    if have == want:
        return g
    if PROMOTE.get(have) and PROMOTE[have].__name__ == want:
        return PROMOTE[have]([g])
    raise SpecError(f"generated {have} cannot be used as {want}")


def make_geom(local_g, opts, scene):
    g = promote(local_g, opts["type"])
    if opts["geography"]:
        g = shapely.segmentize(g, scene.max_segment_m * 1.001)
    g = rgp.transform_geom(g, scene.ct_to(opts["crs"]))
    return fit_dims(g, opts["dims"])


# ----------------------------------------------------------------------------- attribute rules


def to_date(v):
    return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v))


AUTO_RULES = {
    "string": lambda n: {"type": "pattern", "pattern": n + "-{seq:04d}"},
    "integer": lambda n: {"type": "int_range", "range": [1, 100]},
    "number": lambda n: {"type": "float_range", "range": [0, 100], "decimals": 2},
    "boolean": lambda n: {"type": "boolean"},
    "date": lambda n: {"type": "date_range", "range": ["2026-01-01", "2026-12-31"]},
    "timestamp": lambda n: {
        "type": "date_range",
        "range": ["2026-01-01", "2026-12-31"],
    },
}
ATTR_TYPES = {
    "constant",
    "choice",
    "from_list",
    "pattern",
    "int_range",
    "float_range",
    "date_range",
    "boolean",
    "random_string",
    "entity_field",
    "lookup_within",
    "geometry_measure",
}
# measure -> (function on the metric local-frame geometry, {unit: divisor from metres / square metres})
MEASURES = {
    "area": (lambda g: g.area, {"m2": 1, "ha": 1e4, "km2": 1e6}),
    "length": (lambda g: g.length, {"m": 1, "km": 1e3}),
}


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
        return rule["pattern"].format(
            **{**env["fields"], **env["values"], "seq": seq, "i": i}
        )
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
        return "".join(
            rng.choices(
                rule.get("alphabet", string.ascii_uppercase + string.digits),
                k=rule.get("length", 6),
            )
        )
    if t == "entity_field":
        return env["fields"][rule["field"]]
    if t == "geometry_measure":
        m = MEASURES[rule["measure"]]
        return round(
            m[0](env["local"][rule["of"]]) / m[1][rule["unit"]], rule.get("decimals", 3)
        )
    if t == "lookup_within":
        pt = env["geoms"][rule["of"]]
        for rec in env["built"][rule["table"]]["records"]:
            if rec["geoms"][rule["geometry"]].contains(pt):
                return rec["values"][rule["field"]]
        return None
    raise SpecError(f"unknown attribute type {t!r}")


# ----------------------------------------------------------------------------- spec validation against contract


def crs_area_of_use(code):
    try:
        return CRS.from_user_input(code).area_of_use
    except Exception as e:
        raise SpecError(f"unknown CRS {code!r}: {e}") from e


def check_spec(spec, contract, tables, module):
    errs, warns = [], []
    if spec.get("contract") != contract.get("id"):
        errs.append(
            f"spec.contract {spec.get('contract')!r} != contract id {contract.get('id')!r}"
        )
    sc = spec.get("scene") or {}
    for k in ("center", "extent_m"):
        if k not in sc:
            errs.append(f"scene.{k} is missing")
    sp_tables = spec.get("tables") or {}
    errs += [
        f"contract table '{t}' has no entry in spec.tables"
        for t in tables
        if t not in sp_tables
    ]
    errs += [
        f"spec.tables.{t} is not in the contract" for t in sp_tables if t not in tables
    ]
    seen = []
    for tname, ts in sp_tables.items():
        if tname not in tables:
            continue
        props = tables[tname]["props"]
        geo = {n: p for n, p in props.items() if is_geo(p)}
        fn = ts.get("generator")
        if (
            not isinstance(fn, str)
            or fn.startswith("_")
            or not callable(getattr(module, fn, None))
        ):
            errs.append(f"{tname}: generator {fn!r} is not a function in generator.py")
        rules = ts.get("geometry") or {}
        for n, p in geo.items():
            if n not in rules:
                errs.append(
                    f"{tname}.{n}: geometry property has no rule in spec (every geometry must be shown)"
                )
                continue
            try:
                opts = geo_opts(p)
                area = crs_area_of_use(opts["crs"])
            except SpecError as e:
                errs.append(f"{tname}.{e}")
                continue
            r = rules[n]
            if "derive" in r:
                src = r.get("of")
                if r["derive"] not in DERIVES:
                    errs.append(
                        f"{tname}.{n}: unknown derive {r['derive']!r} (have {sorted(DERIVES)})"
                    )
                elif src not in geo or src == n or "derive" in (rules.get(src) or {}):
                    errs.append(
                        f"{tname}.{n}: 'of' must name another entity-sourced geometry property"
                    )
                elif DERIVES[r["derive"]][1] != opts["type"]:
                    errs.append(
                        f"{tname}.{n}: derive {r['derive']} yields Point but subType is {opts['subtype']}"
                    )
                elif (
                    r["derive"] in ("start_point", "end_point")
                    and "line"
                    not in geo[src]
                    .get("logicalTypeOptions", {})
                    .get("subType", "")
                    .lower()
                ):
                    errs.append(
                        f"{tname}.{n}: {r['derive']} needs a line geometry as 'of'"
                    )
            elif r.get("from") != "entity":
                errs.append(f"{tname}.{n}: rule needs 'from: entity' or 'derive'")
            center = sc.get("center") or {}
            if area and not (
                area.west <= center.get("lon", 0) <= area.east
                and area.south <= center.get("lat", 0) <= area.north
            ):
                warns.append(
                    f"{tname}.{n}: scene.center is outside the area of use of {opts['crs']}"
                )
        errs += [
            f"{tname}.{n}: not a geometry property in the contract"
            for n in rules
            if n not in geo
        ]
        attrs = ts.get("attributes") or {}
        for n, r in attrs.items():
            if n not in props or n in geo:
                errs.append(f"{tname}.{n}: not a non-geometry property in the contract")
            elif r.get("type") not in ATTR_TYPES:
                errs.append(f"{tname}.{n}: unknown attribute type {r.get('type')!r}")
            elif r["type"] == "lookup_within" and r.get("table") not in seen:
                errs.append(
                    f"{tname}.{n}: lookup_within table must be listed earlier in spec.tables"
                )
            elif r["type"] == "geometry_measure" and not (
                (rules.get(r.get("of")) or {}).get("from") == "entity"
                and r.get("measure") in MEASURES
                and r.get("unit") in MEASURES[r["measure"]][1]
            ):
                errs.append(
                    f"{tname}.{n}: geometry_measure needs 'of' (an entity-sourced geometry), "
                    f"'measure' {sorted(MEASURES)} and a matching 'unit' "
                    f"{ {k: sorted(v[1]) for k, v in MEASURES.items()} }"
                )
            if (
                n in props
                and n not in geo
                and r.get("null_prob")
                and props[n].get("required")
            ):
                errs.append(f"{tname}.{n}: null_prob on a required property")
        style = ts.get("render") or {}
        if not isinstance(style, dict):
            errs.append(f"{tname}: render must be a mapping")
            style = {}
        if style:
            color_by = style.get("color_by")
            value_type = props.get(color_by, {}).get("logicalType")
            numeric = value_type in ("integer", "number", "decimal", "float", "double")
            categorical = value_type in ("string", "boolean")
            if (
                color_by not in props
                or is_geo(props[color_by])
                or not (numeric or categorical)
            ):
                errs.append(
                    f"{tname}: render.color_by must name a numeric or categorical property"
                )
            if style.get("palette", "YlOrRd") not in rgp.COLORMAPS:
                errs.append(f"{tname}: unknown render.palette {style.get('palette')!r}")
            expected_types = (
                ("polygon", "multipolygon") if numeric else ("point", "multipoint")
            )
            if not any(
                (p.get("logicalTypeOptions") or {}).get("subType", "").lower()
                in expected_types
                for p in geo.values()
            ):
                geometry_kind = "polygon" if numeric else "point"
                errs.append(
                    f"{tname}: render.color_by for {value_type} properties requires a {geometry_kind} geometry"
                )
        warns += [
            f"{tname}.{n}: no attribute rule; using a generic default"
            for n, p in props.items()
            if n not in geo and n not in attrs
        ]
        seen.append(tname)
    return errs, warns


# ----------------------------------------------------------------------------- generation


def build(spec, tables, scene, module):
    seed = spec.get("seed", 0)
    built = {}
    for tname, ts in spec["tables"].items():
        T = tables[tname]
        rng = random.Random(f"{seed}:{tname}")
        geo = {n: p for n, p in T["props"].items() if is_geo(p)}
        rules = ts.get("geometry") or {}
        crs = next(
            (
                geo_opts(T["props"][n])["crs"]
                for n, r in rules.items()
                if r.get("from") == "entity"
            ),
            None,
        )
        ents = getattr(module, ts["generator"])(
            Ctx(rng, scene, ts.get("params"), tname, crs)
        )
        if not isinstance(ents, list) or not all(
            isinstance(e, dict)
            and isinstance(e.get("geoms"), dict)
            and isinstance(e.get("fields"), dict)
            for e in ents
        ):
            raise SpecError(
                f"{tname}: generator {ts['generator']!r} must return a list of entity(...) records"
            )
        attrs = dict(ts.get("attributes") or {})
        for n, p in T["props"].items():
            if n not in geo and n not in attrs:
                attrs[n] = AUTO_RULES.get(p.get("logicalType"), AUTO_RULES["string"])(n)
        records = []
        for i, ent in enumerate(ents):
            geoms, local = {}, {}
            for n, r in rules.items():
                if r.get("from") == "entity":
                    src = ent["geoms"].get(r.get("geom", "main"))
                    if src is None:
                        raise SpecError(
                            f"{tname}.{n}: generator produced no geometry {r.get('geom', 'main')!r}"
                        )
                    if not isinstance(src, shapely.Geometry):
                        raise SpecError(
                            f"{tname}.{n}: generator geometry must be a shapely geometry"
                        )
                    local[n] = src
                    geoms[n] = make_geom(src, geo_opts(geo[n]), scene)
            for n, r in rules.items():
                if "derive" in r:
                    geoms[n] = fit_dims(
                        DERIVES[r["derive"]][0](geoms[r["of"]]),
                        geo_opts(geo[n])["dims"],
                    )
            values = {}
            for n, r in attrs.items():
                if r["type"] == "entity_field" and r.get("field") not in ent["fields"]:
                    raise SpecError(
                        f"{tname}.{n}: generator produced no field {r.get('field')!r}"
                    )
                values[n] = attr_value(
                    r,
                    {
                        "rng": rng,
                        "i": i,
                        "fields": ent["fields"],
                        "values": values,
                        "geoms": geoms,
                        "local": local,
                        "built": built,
                    },
                )
            records.append({"geoms": geoms, "values": values})
        built[tname] = {"records": records}
    return built


# ----------------------------------------------------------------------------- output


def layer_name(T, prop=None):
    return f"{T['layer']}__{prop}" if prop else T["layer"]


def field_columns(T, recs):
    """Non-geometry properties as (names, numpy arrays, null masks) typed after the contract's logicalType."""
    names, arrays, masks = [], [], []
    for n, p in T["props"].items():
        if is_geo(p):
            continue
        dtype = FIELD_DTYPES.get(p.get("logicalType"), object)
        vals = [rec["values"][n] for rec in recs]
        mask = np.array([v is None for v in vals], dtype=bool)
        if dtype is object:
            vals = [None if v is None else str(v) for v in vals]
        else:
            vals = [NULL_FILL[dtype] if v is None else v for v in vals]
        names.append(n)
        arrays.append(np.array(vals, dtype=dtype))
        masks.append(mask)
    return names, arrays, masks


def write_gpkg(path, contract, spec, tables, built, spec_hash, generator_hash):
    if os.path.exists(path):
        os.remove(path)
    note = "Synthetic preview data - generated from the data contract, not real data."
    meta = {
        "SYNTHETIC": "YES",
        "CONTRACT_ID": str(contract.get("id")),
        "SPEC_SHA256": spec_hash,
        "GENERATOR_SHA256": generator_hash,
        "GENERATOR": f"synth-preview {VERSION}",
    }
    for tname in spec["tables"]:
        T, recs = tables[tname], built[tname]["records"]
        names, arrays, masks = field_columns(T, recs)
        geo = [n for n, p in T["props"].items() if is_geo(p)]
        for g in geo or [None]:
            common = dict(
                fields=names,
                field_data=arrays,
                field_mask=masks,
                layer=layer_name(T, g),
                driver="GPKG",
                layer_metadata=meta,
                promote_to_multi=False,
            )
            if g:
                o = geo_opts(T["props"][g])
                wkb = shapely.to_wkb(
                    [rec["geoms"][g] for rec in recs], output_dimension=o["dims"]
                )
                pyogrio.raw.write(
                    path,
                    wkb,
                    geometry_type=o["gpkg_type"],
                    crs=o["crs"],
                    layer_options={
                        "FID": "fid",
                        "GEOMETRY_NAME": "geom",
                        "GEOMETRY_NULLABLE": "NO" if o["required"] else "YES",
                        "DESCRIPTION": f"{note} {T['props'][g].get('description', '')}".strip(),
                    },
                    **common,
                )
            else:
                pyogrio.raw.write(
                    path,
                    None,
                    geometry_type=None,
                    crs=None,
                    layer_options={
                        "FID": "fid",
                        "DESCRIPTION": f"{note} {T['description']}".strip(),
                    },
                    **common,
                )


def spatial_layer_names(path):
    return rgp.spatial_layers(path)


def export_web(gpkg, outdir, stem, layers):
    os.makedirs(outdir, exist_ok=True)
    files = []
    for name in layers:
        dst = os.path.join(outdir, f"{stem}__{name}.geojson")
        if os.path.exists(dst):
            os.remove(dst)
        meta, _, wkb, data = pyogrio.raw.read(gpkg, layer=name)
        ct = Transformer.from_crs(meta["crs"], "EPSG:4326", always_xy=True)
        geoms = [rgp.transform_geom(g, ct) for g in shapely.from_wkb(wkb)]
        pyogrio.raw.write(
            dst,
            shapely.to_wkb(geoms),
            data,
            meta["fields"],
            driver="GeoJSON",
            geometry_type=meta["geometry_type"],
            crs="EPSG:4326",
            promote_to_multi=False,
            layer_options={"RFC7946": "YES", "COORDINATE_PRECISION": "6"},
        )
        files.append(dst)
    return files


# ----------------------------------------------------------------------------- verification (reads the file back)


def is_null(v):
    """pyogrio reads nulls back as None (strings), NaN (numbers) or NaT (dates)."""
    if v is None:
        return True
    if isinstance(v, (float, np.floating)):
        return math.isnan(v)
    if isinstance(v, np.datetime64):
        return bool(np.isnat(v))
    return False


def seg_len(a, b, crs):
    if crs.is_geographic:
        return crs.get_geod().line_length([a[0], b[0]], [a[1], b[1]])
    return math.hypot(b[0] - a[0], b[1] - a[1])


def verify(path, contract, spec, tables, scene):
    res = []
    ok = lambda cond, msg: res.append(("PASS" if cond else "FAIL", msg))
    present = [str(n) for n, _ in pyogrio.list_layers(path)]
    infos = {n: pyogrio.read_info(path, layer=n) for n in present}
    ok(
        all(
            (i.get("layer_metadata") or {}).get("SYNTHETIC") == "YES"
            for i in infos.values()
        ),
        "every layer is marked SYNTHETIC=YES in the file's own metadata",
    )
    expect_layers = 0
    for tname in spec["tables"]:
        T = tables[tname]
        geo = {n: geo_opts(p) for n, p in T["props"].items() if is_geo(p)}
        expect_layers += len(geo) or 1
        names = [layer_name(T, g) for g in geo] or [layer_name(T)]
        lyrs = dict(zip(list(geo) or [None], names))
        ok(all(nm in infos for nm in names), f"{tname}: layers present {names}")
        if not all(nm in infos for nm in names):
            continue
        counts = {infos[nm]["features"] for nm in names}
        n = counts.pop() if len(counts) == 1 else -1
        ok(n >= 0, f"{tname}: all layers have the same number of records")
        ok(
            MIN_RECORDS <= n <= MAX_RECORDS,
            f"{tname}: {n} records (allowed {MIN_RECORDS}-{MAX_RECORDS})",
        )
        meta, _, _, data = pyogrio.raw.read(path, layer=names[0], read_geometry=False)
        columns = dict(zip(meta["fields"], data))
        for pn, p in T["props"].items():
            if is_geo(p):
                continue
            vals = list(columns.get(pn, []))
            if p.get("required"):
                ok(
                    pn in columns and not any(is_null(v) for v in vals),
                    f"{tname}.{pn}: required, no nulls",
                )
            if p.get("primaryKey"):
                ok(
                    pn in columns and len(set(vals)) == len(vals),
                    f"{tname}.{pn}: primary key is unique",
                )
        geoms = {}
        for gn, o in geo.items():
            info = infos[lyrs[gn]]
            ok(
                info["geometry_type"] == o["gpkg_type"],
                f"{tname}.{gn}: geometry type {o['gpkg_type']} (file has {info['geometry_type']})",
            )
            code = info["crs"] or "none"
            ok(
                code.upper() == o["crs"].upper(),
                f"{tname}.{gn}: CRS {o['crs']} (file has {code})",
            )
            _, fids, wkb, _ = pyogrio.raw.read(path, layer=lyrs[gn], return_fids=True)
            geoms[gn] = dict(zip(fids.tolist(), shapely.from_wkb(wkb)))
            gs = list(geoms[gn].values())
            ok(
                all(g is not None and g.is_valid and not g.is_empty for g in gs),
                f"{tname}.{gn}: all geometries valid and non-empty",
            )
            half, back = scene.half + 1.0, scene.ct_from(o["crs"])
            inwin = True
            for g in gs:
                x0, y0, x1, y1 = rgp.transform_geom(g, back).bounds
                inwin &= x0 >= -half and x1 <= half and y0 >= -half and y1 <= half
            ok(
                inwin,
                f"{tname}.{gn}: every vertex lies inside the {scene.extent / 1000:g} km scene window (no outliers)",
            )
            if o["geography"] and o["type"] != "Point":
                crs = CRS.from_user_input(code)
                longest = max(
                    seg_len(a, b, crs)
                    for g in gs
                    for path_ in iter_paths(g)
                    for a, b in zip(path_, path_[1:])
                )
                ok(
                    longest <= scene.max_segment_m * 1.02,
                    f"{tname}.{gn}: geography densified (longest segment {longest:.0f} m)",
                )
        for gn, r in (spec["tables"][tname].get("geometry") or {}).items():
            if "derive" in r:
                fn = DERIVES[r["derive"]][0]
                bad = sum(
                    g.distance(fn(geoms[r["of"]][fid])) > 1e-9
                    for fid, g in geoms[gn].items()
                )
                ok(
                    bad == 0,
                    f"{tname}.{gn} = {r['derive']}({r['of']}) for every record",
                )
    ok(
        len(present) == expect_layers,
        f"file has {len(present)} layers (expected {expect_layers})",
    )
    return res


# ----------------------------------------------------------------------------- main


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(
        description="Create a validated synthetic preview from a data contract + scene spec"
    )
    ap.add_argument("--contract", required=True)
    ap.add_argument("--out", default="out")
    ap.add_argument("--size", type=int, default=400, help="PNG width/height in pixels")
    ap.add_argument(
        "--no-web", action="store_true", help="skip the WGS84 GeoJSON export"
    )
    args = ap.parse_args()

    contract = load_yaml(args.contract)
    outdir = os.path.join(args.out, str(contract["id"]))
    spec_path = os.path.join(outdir, "spec.scene.yaml")
    if not os.path.isfile(spec_path):
        raise SystemExit(
            f"{spec_path} does not exist; write the scene spec there first"
        )
    spec = load_yaml(spec_path)
    generator_path = os.path.join(outdir, "generator.py")
    if not os.path.isfile(generator_path):
        raise SystemExit(
            f"{generator_path} does not exist; write the table generator functions there first"
        )
    try:
        module = load_generators(generator_path)
    except Exception:
        traceback.print_exc()
        print("ERROR", f"{generator_path} could not be imported")
        sys.exit(2)
    tables = parse_contract(contract)
    errs, warns = check_spec(spec, contract, tables, module)
    for w in warns:
        print("WARN", w)
    if errs:
        for e in errs:
            print("ERROR", e)
        sys.exit(2)

    scene = Scene(spec["scene"])
    os.makedirs(outdir, exist_ok=True)
    gpkg = os.path.join(outdir, "preview.gpkg")
    with open(spec_path, "rb") as f:
        spec_hash = hashlib.sha256(f.read()).hexdigest()
    with open(generator_path, "rb") as f:
        generator_hash = hashlib.sha256(f.read()).hexdigest()

    try:
        built = build(spec, tables, scene, module)
    except SpecError as e:
        print("ERROR", e)
        sys.exit(2)
    except Exception:
        traceback.print_exc()
        print(
            "ERROR",
            "a generator function in generator.py raised an exception (see traceback above)",
        )
        sys.exit(2)
    write_gpkg(gpkg, contract, spec, tables, built, spec_hash, generator_hash)
    results = verify(gpkg, contract, spec, tables, scene)

    files = [spec_path, generator_path, gpkg]
    spatial_names = spatial_layer_names(gpkg)
    web_files = []
    if not args.no_web:
        web_files = export_web(
            gpkg, os.path.join(outdir, "web"), "preview", spatial_names
        )
        files += web_files

    png = os.path.join(outdir, "preview.png")
    styles, web_styles = {}, {}
    for tname, ts in spec["tables"].items():
        if ts.get("render"):
            T = tables[tname]
            style = ts["render"]
            values = [
                record["values"][style["color_by"]]
                for record in built[tname]["records"]
            ]
            value_type = T["props"][style["color_by"]].get("logicalType")
            if value_type in ("integer", "number", "decimal", "float", "double"):
                web_style = rgp.color_map_style(
                    values, style["color_by"], style.get("palette", "YlOrRd")
                )
                geometry_types = ("Polygon", "MultiPolygon")
            else:
                web_style = rgp.categorical_color_style(
                    values, style["color_by"], style.get("palette", "tab10")
                )
                geometry_types = ("Point", "MultiPoint")
            for n, p in T["props"].items():
                if is_geo(p) and geo_opts(p)["type"] in geometry_types:
                    name = layer_name(T, n)
                    if web_style:
                        styles[name] = web_style
                        web_styles[name] = web_style
    rgp.render(
        rgp.read_layers(gpkg, styles=styles),
        png,
        args.size,
        0.05,
        len(spatial_names) > 1,
        "white",
        spec.get("label", "Synthetic preview"),
        rgp.is_geographic(gpkg),
    )
    files.append(png)
    shutil.copyfile(args.contract, os.path.join(outdir, "contract.yaml"))
    files.append(os.path.join(outdir, "contract.yaml"))

    for status, msg in results:
        print(f"{status}  {msg}")
    failed = [m for s, m in results if s == "FAIL"]
    report = {
        "contract": contract["id"],
        "name": contract.get("name", contract["id"]),
        "generator": f"synth-preview {VERSION}",
        "spec_sha256": spec_hash,
        "generator_sha256": generator_hash,
        "seed": spec.get("seed"),
        "warnings": warns,
        "checks": [{"status": s, "check": m} for s, m in results],
        "records": {t: len(b["records"]) for t, b in built.items()},
        "layers": [
            {
                "name": n,
                "file": os.path.relpath(f, outdir).replace(os.sep, "/"),
                **({"style": web_styles[n]} if n in web_styles else {}),
            }
            for n, f in zip(spatial_names, web_files)
        ],
        "files": [os.path.relpath(f, outdir).replace(os.sep, "/") for f in files]
        + ["report.json"],
    }
    with open(os.path.join(outdir, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(
        f"\n{len(results) - len(failed)}/{len(results)} checks passed; wrote {len(files) + 1} files to {outdir}"
    )
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
