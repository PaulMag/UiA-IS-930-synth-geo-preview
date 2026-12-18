# Databricks notebook source
# Aggregate statistics for a polygon table, in the stats/<contract-id>.yaml format of the synth-geo-preview skill
# (see .github/skills/synth-geo-preview/reference.md, "Statistics file"). Defaults are for N50 alpinbakke.
# Only aggregates are written: groups smaller than min_group_size are merged or left out, and min/max/bbox are
# rounded. The table is collected to the driver, which is fine for N50-sized tables (thousands of rows).

# COMMAND ----------

# MAGIC %pip install shapely pyproj pyyaml scipy scikit-image

# COMMAND ----------

dbutils.widgets.text("table", "", "Source table (catalog.schema.table)")
dbutils.widgets.text("geometry_column", "omrade", "Geometry column")
dbutils.widgets.dropdown(
    "geometry_format", "wkb", ["wkb", "wkt", "geojson", "native"], "Geometry encoding"
)
dbutils.widgets.text("source_crs", "EPSG:4326", "CRS of the geometry column")
dbutils.widgets.text("metric_crs", "EPSG:25833", "Projected metre CRS for measurements")
dbutils.widgets.text("contract_id", "n50-arealdekke", "Contract id")
dbutils.widgets.text("contract_table", "N50 alpinbakke", "Table name in the contract")
dbutils.widgets.text("min_group_size", "10", "Minimum features per statistic")
dbutils.widgets.text("cluster_eps_m", "1000", "Cluster distance between centroids (m)")
dbutils.widgets.text(
    "erosion_distances_m", "10,25,50,100", "Inward buffer distances for erosion (m)"
)
dbutils.widgets.text("skeleton_cell_m", "5", "Raster cell size for centreline measures (m)")
dbutils.widgets.text(
    "regions_table", "", "Optional region polygons (same encoding and CRS)"
)
dbutils.widgets.text("regions_name_column", "fylkesnavn", "Region name column")
dbutils.widgets.text("regions_geometry_column", "omrade", "Region geometry column")
dbutils.widgets.text(
    "output_path",
    "",
    "Optional output file, e.g. /Volumes/<catalog>/<schema>/<volume>/x.yaml",
)

# COMMAND ----------

import datetime as dt
import math

import numpy as np
import pandas as pd
import shapely
import yaml
from pyproj import Transformer
from pyspark.sql import functions as F
from scipy import ndimage
from skimage.morphology import skeletonize

W = dbutils.widgets.get
TABLE, GEOM_COL, FMT = W("table"), W("geometry_column"), W("geometry_format")
SRC_CRS, METRIC_CRS = W("source_crs"), W("metric_crs")
CONTRACT_ID, CONTRACT_TABLE = W("contract_id"), W("contract_table")
MIN = int(W("min_group_size"))
EPS = float(W("cluster_eps_m"))
EROSION = [float(d) for d in W("erosion_distances_m").split(",") if d.strip()]
CELL = float(W("skeleton_cell_m"))
MAX_CELLS = 1_000_000  # larger features get a coarser cell
KERNEL = np.ones((3, 3), int)
REGIONS, REGION_NAME, REGION_GEOM = (
    W("regions_table"),
    W("regions_name_column"),
    W("regions_geometry_column"),
)
OUTPUT = W("output_path")
if not TABLE:
    raise ValueError("set the 'table' widget")

NUMERIC = {"byte", "short", "integer", "long", "float", "double", "decimal"}


# ----------------------------------------------------------------------------- helpers


def sig(x, digits=3):
    """Round to significant digits and return a plain Python number."""
    x = float(x)
    if x == 0:
        return 0
    if not math.isfinite(x):
        return x
    r = float(f"{x:.{digits}g}")
    return int(r) if r.is_integer() and abs(r) >= 1 else r


def frac(x):
    return round(float(x), 3)


def quantiles(values, keys):
    v = np.asarray(values, dtype=float)
    v = v[np.isfinite(v)]
    if len(v) < MIN:
        return None
    out = {}
    for k in keys:
        if k in ("min", "max"):
            out[k] = sig(v.min() if k == "min" else v.max(), 2)
        else:
            out[k] = sig(np.percentile(v, int(k[1:])))
    return out


def binned_shares(counts, total):
    """Shares per sorted key; consecutive keys are merged until each bin has at least MIN features."""
    bins, start, acc = [], None, 0
    for key, c in counts:
        start = key if start is None else start
        acc += c
        if acc >= MIN:
            bins.append([start, key, acc])
            start, acc = None, 0
    if acc:
        if not bins:
            return None
        bins[-1][1] = counts[-1][0]
        bins[-1][2] += acc
    return {(str(a) if a == b else f"{a}-{b}"): frac(c / total) for a, b, c in bins}


def decode(values, fmt):
    if fmt in ("wkb", "native"):
        return shapely.from_wkb(
            [
                None if v is None else (v if isinstance(v, str) else bytes(v))
                for v in values
            ]
        )
    if fmt == "wkt":
        return shapely.from_wkt(list(values))
    return shapely.from_geojson(list(values))


def geometry_expr(col, fmt):
    return F.expr(f"ST_AsBinary(`{col}`)") if fmt == "native" else F.col(col)


def reproject(geoms, src, dst):
    if src == dst:
        return geoms
    t = Transformer.from_crs(src, dst, always_xy=True)
    return shapely.transform(
        geoms, lambda xy: np.column_stack(t.transform(xy[:, 0], xy[:, 1]))
    )


def components(n, pairs):
    """Connected components of an undirected graph (union-find); pairs has shape (2, k)."""
    parent = np.arange(n)

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a, b in pairs.T:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return np.array([find(i) for i in range(n)])


def rectangle_axis(geom):
    """(elongation, long-axis bearing 0-180 from grid north) of the minimum rotated rectangle."""
    r = shapely.minimum_rotated_rectangle(geom)
    if r.geom_type != "Polygon":
        return math.nan, math.nan
    c = np.asarray(r.exterior.coords)
    e1, e2 = c[1] - c[0], c[2] - c[1]
    l1, l2 = math.hypot(*e1), math.hypot(*e2)
    if min(l1, l2) == 0:
        return math.nan, math.nan
    v = e1 if l1 >= l2 else e2
    return max(l1, l2) / min(l1, l2), math.degrees(math.atan2(v[0], v[1])) % 180


def axial_spread_deg(angles_deg):
    """Circular standard deviation of axial angles (0 and 180 are the same direction)."""
    t = np.radians(np.asarray(angles_deg)) * 2
    r = math.hypot(np.cos(t).mean(), np.sin(t).mean())
    return math.degrees(math.sqrt(-2 * math.log(max(r, 1e-12))) / 2)


def polygon_parts(geom):
    return [p for p in getattr(geom, "geoms", [geom]) if p.geom_type == "Polygon"]


def ring_dimension(line, min_step):
    """Divider-style fractal dimension: resample the ring at halving steps and fit log length against log step."""
    length = line.length
    steps = [length / 2**k for k in range(3, 13) if length / 2**k >= min_step]
    if len(steps) < 3:
        return math.nan
    measured = []
    for s in steps:
        c = shapely.get_coordinates(
            shapely.line_interpolate_point(line, np.arange(0, length, s))
        )
        c = np.vstack([c, c[:1]])
        measured.append(np.hypot(*np.diff(c, axis=0).T).sum())
    slope = np.polyfit(np.log(steps), np.log(measured), 1)[0]
    return min(2.0, max(1.0, 1 - slope))


def edge_measures(geom):
    """(fractal dimension, median absolute turning angle in degrees, median segment length) of the outer ring."""
    parts = polygon_parts(geom)
    if not parts:
        return math.nan, math.nan, math.nan
    c = np.asarray(max(parts, key=lambda p: p.area).exterior.coords)
    seg = np.diff(c, axis=0)
    seg_len = np.hypot(seg[:, 0], seg[:, 1])
    seg, seg_len = seg[seg_len > 0], seg_len[seg_len > 0]
    if len(seg) < 3:
        return math.nan, math.nan, math.nan
    heading = np.arctan2(seg[:, 1], seg[:, 0])
    turn = (np.diff(np.append(heading, heading[0])) + math.pi) % (2 * math.pi) - math.pi
    spacing = float(np.median(seg_len))
    return (
        ring_dimension(shapely.LineString(c), spacing),
        math.degrees(np.median(np.abs(turn))),
        spacing,
    )


def max_width(geom):
    """Diameter of the largest circle that fits inside the polygon."""
    parts = polygon_parts(geom)
    if not parts:
        return math.nan
    p = max(parts, key=lambda q: q.area)
    tol = max(p.length / 1000, 0.5)
    if hasattr(shapely, "maximum_inscribed_circle"):
        return 2 * shapely.maximum_inscribed_circle(p, tol).length
    from shapely.ops import polylabel

    return 2 * polylabel(p, tol).distance(p.boundary)


def neighbour_count(mask):
    return ndimage.convolve(mask.astype(int), KERNEL, mode="constant") - mask


def path_length(mask, cell):
    """Length of 8-connected pixel paths; a diagonal step counts only where no orthogonal step joins the pixels."""
    m = mask
    orth = (m[1:, :] & m[:-1, :]).sum() + (m[:, 1:] & m[:, :-1]).sum()
    d1 = m[1:, 1:] & m[:-1, :-1] & ~m[1:, :-1] & ~m[:-1, 1:]
    d2 = m[1:, :-1] & m[:-1, 1:] & ~m[1:, 1:] & ~m[:-1, :-1]
    return cell * (orth + math.sqrt(2) * (d1.sum() + d2.sum()))


def split_branches(sk):
    """Neighbour counts, junction pixels, and labelled branches (skeleton minus junctions) with their slices."""
    nb = neighbour_count(sk)
    junction = sk & (nb >= 3)
    labels, _ = ndimage.label(sk & ~junction, structure=KERNEL)
    return nb, junction, labels, ndimage.find_objects(labels)


def padded(sl, shape):
    return tuple(slice(max(s.start - 1, 0), min(s.stop + 1, n)) for s, n in zip(sl, shape))


def prune_spurs(sk, radius, cell):
    """Remove end branches shorter than their own width; they come from bumps in the outline, not from real arms."""
    nb, junction, labels, objs = split_branches(sk)
    for i, sl in enumerate(objs, 1):
        if sl is None:
            continue
        sl = padded(sl, sk.shape)
        b = labels[sl] == i
        if not (b & (nb[sl] == 1)).any():
            continue
        if not (ndimage.binary_dilation(b, structure=KERNEL) & junction[sl]).any():
            continue
        if path_length(b, cell) < 2 * np.median(radius[sl][b]):
            sk[sl][b] = False
    return sk


def skeleton_measures(geom, cell):
    """Centreline length, endpoints, junctions, width variation and per-branch (length, width, sinuosity)."""
    p = geom.buffer(-cell).buffer(cell)
    if p.is_empty:
        return None
    x0, y0, x1, y1 = p.bounds
    cell = max(cell, math.sqrt((x1 - x0) * (y1 - y0) / MAX_CELLS))
    X, Y = np.meshgrid(np.arange(x0, x1 + cell, cell), np.arange(y0, y1 + cell, cell))
    mask = np.pad(shapely.contains_xy(p, X, Y), 1)
    if mask.sum() < 10:
        return None
    radius = ndimage.distance_transform_edt(mask) * cell
    sk = prune_spurs(skeletonize(mask), radius, cell)
    nb, junction, labels, objs = split_branches(sk)
    branches = []
    for i, sl in enumerate(objs, 1):
        if sl is None:
            continue
        b = labels[sl] == i
        length = max(path_length(b, cell), cell)
        ends = np.argwhere(b & (neighbour_count(b) == 1))
        chord = cell * math.hypot(*(ends[0] - ends[-1])) if len(ends) == 2 else 0
        branches.append(
            (
                length,
                2 * float(np.median(radius[sl][b])),
                length / chord if chord >= 2 * cell else math.nan,
            )
        )
    r = radius[sk]
    if not len(r):
        return None
    return {
        "length": path_length(sk, cell),
        "endpoints": int((sk & (nb == 1)).sum()),
        "junctions": ndimage.label(junction, structure=KERNEL)[1],
        "width_cv": float(r.std() / r.mean()),
        "branches": branches,
    }


def neck_ratios(m, max_w):
    """Share of the max width at which erosion first splits a feature into two sizeable parts (1 = never splits)."""
    largest = [max(polygon_parts(x), key=lambda q: q.area) if polygon_parts(x) else None for x in m]
    largest = np.array(largest, dtype=object)
    ratio = np.where(np.isfinite(max_w), 1.0, np.nan)
    todo = np.isfinite(max_w)
    for f in np.round(np.arange(0.1, 1.0, 0.1), 1):
        idx = np.flatnonzero(todo)
        for i, e in zip(idx, shapely.buffer(largest[idx], -f * max_w[idx] / 2)):
            areas = shapely.area(shapely.get_parts(e))
            if (areas >= 0.05 * areas.sum()).sum() >= 2:
                ratio[i], todo[i] = f, False
    return ratio


# ----------------------------------------------------------------------------- attributes


def attribute_stats(series, type_name):
    nulls = series.isna()
    out = {"null_fraction": frac(nulls.mean())}
    vals = series[~nulls]
    if len(vals) < MIN:
        return out
    if type_name in NUMERIC:
        arr = vals.astype(float)
        out["distinct_fraction"] = frac(vals.nunique() / len(vals))
        out["range"] = [sig(arr.min(), 2), sig(arr.max(), 2)]
        out["quantiles"] = quantiles(arr, ["p05", "p25", "p50", "p75", "p95"])
    elif type_name == "boolean":
        out["true_fraction"] = frac(vals.astype(bool).mean())
    elif type_name in ("date", "timestamp", "timestamp_ntz"):
        dates = pd.to_datetime(vals)
        out["range"] = [str(dates.min().date()), str(dates.max().date())]
        years = dates.dt.year.value_counts().sort_index()
        out["by_year"] = binned_shares(list(years.items()), len(vals))
    else:
        text = vals.astype(str)
        counts = text.value_counts()
        out["distinct_count"] = int(len(counts))
        top = {k: frac(c / len(text)) for k, c in counts.head(20).items() if c >= MIN}
        rest = 1 - sum(top.values())
        if rest > 0.0005:
            top["other"] = frac(rest)
        out["top_values"] = top
        out["length"] = quantiles(text.str.len(), ["p10", "p50", "p90"])
    return {k: v for k, v in out.items() if v is not None}


# ----------------------------------------------------------------------------- geometry


def region_shares(metric_geoms):
    rdf = (
        spark.table(REGIONS)
        .select(
            F.col(REGION_NAME).alias("name"),
            geometry_expr(REGION_GEOM, FMT).alias("geom"),
        )
        .toPandas()
    )
    regions = reproject(decode(rdf["geom"], FMT), SRC_CRS, METRIC_CRS)
    points = shapely.point_on_surface(metric_geoms)
    idx_points, idx_regions = shapely.STRtree(regions).query(points, predicate="within")
    names = pd.Series("other", index=range(len(points)))
    first = pd.Series(idx_regions, index=idx_points).groupby(level=0).first()
    names[first.index] = rdf["name"].astype(str).to_numpy()[first.to_numpy()]
    counts = names.value_counts()
    shares = {
        k: frac(c / len(names)) for k, c in counts.items() if c >= MIN and k != "other"
    }
    rest = 1 - sum(shares.values())
    if rest > 0.0005:
        shares["other"] = frac(rest)
    return shares


def polygon_stats(raw):
    present = np.array([g is not None and not g.is_empty for g in raw])
    out = {"null_fraction": frac(1 - present.mean())}
    g = raw[present]
    invalid = ~shapely.is_valid(g)
    out["invalid_fraction"] = frac(invalid.mean())
    g = np.where(invalid, shapely.make_valid(g), g)
    types = pd.Series([x.geom_type for x in g]).value_counts()
    out["geometry_type"] = types.index[0]
    if out["geometry_type"] not in ("Polygon", "MultiPolygon"):
        raise ValueError(
            f"this script computes polygon statistics; the column holds {out['geometry_type']}"
        )
    out["crs"] = SRC_CRS

    x0, y0, x1, y1 = shapely.total_bounds(reproject(g, SRC_CRS, "EPSG:4326"))
    out["bbox_wgs84"] = [
        math.floor(x0 * 10) / 10,
        math.floor(y0 * 10) / 10,
        math.ceil(x1 * 10) / 10,
        math.ceil(y1 * 10) / 10,
    ]

    m = reproject(g, SRC_CRS, METRIC_CRS)
    n = len(m)
    area, perimeter = shapely.area(m), shapely.length(m)
    out["area_m2"] = quantiles(
        area, ["min", "p01", "p05", "p25", "p50", "p75", "p95", "p99", "max"]
    )
    out["perimeter_m"] = quantiles(perimeter, ["p05", "p50", "p95"])
    out["vertex_count"] = quantiles(
        shapely.get_num_coordinates(m), ["p10", "p50", "p90", "max"]
    )
    out["compactness"] = quantiles(
        4 * math.pi * area / perimeter**2, ["p10", "p50", "p90"]
    )
    axes = np.array([rectangle_axis(x) for x in m])
    out["elongation"] = quantiles(axes[:, 0], ["p10", "p50", "p90"])
    bearings = axes[:, 1][np.isfinite(axes[:, 1])]
    if len(bearings) >= MIN:
        hist, _ = np.histogram(bearings, bins=range(0, 181, 30))
        out["axis_orientation_deg"] = {
            f"{a}-{a + 30}": frac(c / len(bearings))
            for a, c in zip(range(0, 180, 30), hist)
        }

    hull = shapely.convex_hull(m)
    out["convexity"] = quantiles(area / shapely.area(hull), ["p10", "p50", "p90"])
    out["hull_perimeter_ratio"] = quantiles(
        perimeter / shapely.length(hull), ["p10", "p50", "p90"]
    )
    edges = np.array([edge_measures(x) for x in m])
    out["fractal_dimension"] = quantiles(edges[:, 0], ["p10", "p50", "p90"])
    out["turning_angle_deg"] = quantiles(edges[:, 1], ["p10", "p50", "p90"])
    out["segment_length_m"] = quantiles(edges[:, 2], ["p10", "p50", "p90"])

    # for a long strip 2*area/perimeter is its width; a blob gives a much larger value
    out["mean_width_m"] = quantiles(2 * area / perimeter, ["p10", "p50", "p90"])
    max_w = np.array([max_width(x) for x in m])
    out["max_width_m"] = quantiles(max_w, ["p10", "p50", "p90"])
    erosion = {}
    for d in EROSION:
        q = quantiles(shapely.area(shapely.buffer(m, -d)) / area, ["p25", "p50", "p75"])
        if q:
            erosion[sig(d)] = q
    out["erosion_area_share"] = erosion or None
    bays = []
    for geom, h in zip(m, hull):
        pockets = getattr(h.difference(geom), "geoms", [h.difference(geom)])
        bays.append(
            sum(
                1
                for p in pockets
                if p.geom_type == "Polygon" and p.area >= 0.01 * h.area
            )
        )
    out["bays_per_feature"] = quantiles(bays, ["p10", "p50", "p90", "max"])

    skel = [s for s in (skeleton_measures(x, CELL) for x in m) if s]
    out["centerline_length_m"] = quantiles([s["length"] for s in skel], ["p10", "p50", "p90"])
    ends = np.array([s["endpoints"] for s in skel])
    junctions = np.array([s["junctions"] for s in skel])
    out["endpoints_per_feature"] = quantiles(ends, ["p10", "p50", "p90", "max"])
    out["junctions_per_feature"] = quantiles(junctions, ["p10", "p50", "p90", "max"])
    if len(skel) >= MIN:
        out["single_run_fraction"] = frac(((ends == 2) & (junctions == 0)).mean())
    br = np.array([b for s in skel for b in s["branches"]]).reshape(-1, 3)
    out["branch_length_m"] = quantiles(br[:, 0], ["p10", "p50", "p90"])
    out["local_width_m"] = quantiles(br[:, 1], ["p10", "p50", "p90"])
    out["branch_aspect"] = quantiles(br[:, 0] / br[:, 1], ["p10", "p50", "p90"])
    out["centerline_sinuosity"] = quantiles(br[:, 2], ["p10", "p50", "p90"])
    out["width_cv"] = quantiles([s["width_cv"] for s in skel], ["p10", "p50", "p90"])
    out["neck_ratio"] = quantiles(neck_ratios(m, max_w), ["p10", "p50", "p90"])

    parts, part_of = shapely.get_parts(m, return_index=True)
    holes = np.bincount(
        part_of, weights=shapely.get_num_interior_rings(parts), minlength=n
    )
    out["holes_fraction"] = frac((holes > 0).mean())
    hole_counts, hole_areas, hole_shares, hole_elong = [], [], [], []
    for geom in m:
        polys = polygon_parts(geom)
        rings = [shapely.Polygon(r) for p in polys for r in p.interiors]
        if rings:
            areas = [r.area for r in rings]
            hole_counts.append(len(rings))
            hole_areas += areas
            hole_elong += [rectangle_axis(r)[0] for r in rings]
            hole_shares.append(
                sum(areas) / sum(shapely.Polygon(p.exterior).area for p in polys)
            )
    out["holes_per_holed_feature"] = quantiles(hole_counts, ["p50", "p90", "max"])
    out["hole_area_m2"] = quantiles(hole_areas, ["p10", "p50", "p90", "max"])
    out["hole_area_share"] = quantiles(hole_shares, ["p10", "p50", "p90"])
    out["hole_elongation"] = quantiles(hole_elong, ["p10", "p50", "p90"])
    if out["geometry_type"] == "MultiPolygon":
        out["parts_per_feature"] = quantiles(
            np.bincount(part_of, minlength=n), ["p50", "p90", "max"]
        )

    tree = shapely.STRtree(m)
    a, b = tree.query(m, predicate="intersects")
    keep = a < b
    a, b = a[keep], b[keep]
    shared = shapely.area(shapely.intersection(m[a], m[b]))
    overlap = (
        shared > 1.0
    )  # m2; smaller shared areas are treated as numerical noise along a common border
    overlapping = np.zeros(n, bool)
    overlapping[a[overlap]] = overlapping[b[overlap]] = True
    touching = np.zeros(n, bool)
    touching[a[~overlap]] = touching[b[~overlap]] = True
    out["overlap_fraction"] = frac(overlapping.mean())
    out["touching_fraction"] = frac(touching.mean())
    out["neighbours_per_feature"] = quantiles(
        np.bincount(np.concatenate([a, b]), minlength=n), ["p50", "p90", "max"]
    )
    (src_idx, _), dist = tree.query_nearest(m, exclusive=True, return_distance=True)
    nearest = pd.Series(dist).groupby(src_idx).min()
    out["nearest_neighbour_m"] = quantiles(nearest, ["p10", "p50", "p90"])

    centroids = shapely.centroid(m)
    pairs = shapely.STRtree(centroids).query(
        centroids, predicate="dwithin", distance=EPS
    )
    labels = components(n, pairs[:, pairs[0] != pairs[1]])
    sizes = pd.Series(labels).value_counts()
    clusters = sizes[sizes >= 2]
    dist_stats = {
        "clustering": {
            "method": "connected components of centroids (DBSCAN with min_samples 2)",
            "eps_m": EPS,
        },
        "cluster_count": int(len(clusters)),
        "noise_fraction": frac((sizes == 1).sum() / n),
        "features_per_cluster": quantiles(clusters.to_numpy(), ["p50", "p90", "max"]),
    }
    bounds = pd.DataFrame(shapely.bounds(m), columns=["x0", "y0", "x1", "y1"]).assign(
        label=labels
    )
    bounds = (
        bounds[bounds["label"].isin(clusters.index)]
        .groupby("label")
        .agg(x0=("x0", "min"), y0=("y0", "min"), x1=("x1", "max"), y1=("y1", "max"))
    )
    dist_stats["cluster_extent_m"] = quantiles(
        np.maximum(bounds.x1 - bounds.x0, bounds.y1 - bounds.y0), ["p50", "p90", "max"]
    )
    spreads = [
        axial_spread_deg(axes[labels == lab, 1][np.isfinite(axes[labels == lab, 1])])
        for lab in clusters.index
        if clusters[lab] >= 3
    ]
    dist_stats["within_cluster_axis_spread_deg"] = quantiles(spreads, ["p50", "p90"])
    if REGIONS:
        dist_stats["share_by_region"] = region_shares(m)
    out["distribution"] = {k: v for k, v in dist_stats.items() if v is not None}
    return {k: v for k, v in out.items() if v is not None}


# COMMAND ----------

src = spark.table(TABLE)
types = {f.name: f.dataType.typeName().split("(")[0] for f in src.schema.fields}
attr_cols = [
    c
    for c in src.columns
    if c != GEOM_COL and types[c] not in ("binary", "geometry", "geography")
]
pdf = src.select(*attr_cols, geometry_expr(GEOM_COL, FMT).alias("__geom")).toPandas()
if len(pdf) < MIN:
    raise ValueError(
        f"the table has fewer than {MIN} rows; no statistics can be published"
    )

stats = {
    "stats_version": 1,
    "contract": CONTRACT_ID,
    "computed_at": dt.date.today().isoformat(),
    "min_group_size": MIN,
    "tables": {
        CONTRACT_TABLE: {
            "record_count": int(len(pdf)),
            "attributes": {c: attribute_stats(pdf[c], types[c]) for c in attr_cols},
            "geometry": {GEOM_COL: polygon_stats(decode(pdf["__geom"], FMT))},
        }
    },
}

text = (
    f"# Aggregate statistics for {CONTRACT_ID}, computed from {TABLE} on Databricks.\n"
    f"# Measurements in {METRIC_CRS}; every value describes at least {MIN} features.\n"
    + yaml.safe_dump(stats, sort_keys=False, allow_unicode=True, width=120)
)
print(text)
if OUTPUT:
    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"wrote {OUTPUT}")
