"""Render all geometry layers of a GeoPackage to a small PNG preview (default 400x400 px).

Requires GDAL (osgeo) and matplotlib, e.g. the Python bundled with QGIS/OSGeo4W:

    cmd /c "call %LOCALAPPDATA%\\Programs\\OSGeo4W\\bin\\o4w_env.bat && python render_gpkg_preview.py data.gpkg"
"""
import argparse
import math
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.collections import LineCollection, PatchCollection
from matplotlib.patches import PathPatch
from matplotlib.path import Path
from osgeo import gdal, ogr, osr

gdal.UseExceptions()

COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b", "#e377c2", "#17becf"]
DRAW_ORDER = {"polygon": 0, "line": 1, "point": 2}


def flatten(geom):
    """Yield simple 2D parts as ('point'|'line'|'polygon', data)."""
    if geom is None or geom.IsEmpty():
        return
    if geom.HasCurveGeometry():
        geom = geom.GetLinearGeometry()
    gtype = ogr.GT_Flatten(geom.GetGeometryType())
    if gtype == ogr.wkbPoint:
        yield "point", (geom.GetX(), geom.GetY())
    elif gtype == ogr.wkbLineString:
        yield "line", [(x, y) for x, y, *_ in geom.GetPoints()]
    elif gtype == ogr.wkbPolygon:
        rings = []
        for i in range(geom.GetGeometryCount()):
            pts = geom.GetGeometryRef(i).GetPoints() or []
            if pts:
                rings.append([(x, y) for x, y, *_ in pts])
        if rings:
            yield "polygon", rings
    else:  # Multi*, GeometryCollection, PolyhedralSurface, TIN
        for i in range(geom.GetGeometryCount()):
            yield from flatten(geom.GetGeometryRef(i))


def polygon_path(rings):
    verts, codes = [], []
    for ring in rings:
        verts += ring
        codes += [Path.MOVETO] + [Path.LINETO] * (len(ring) - 2) + [Path.CLOSEPOLY]
    return Path(verts, codes)


def read_layers(path, only=None):
    ds = ogr.Open(path)
    target_srs, layers = None, []
    for i in range(ds.GetLayerCount()):
        lyr = ds.GetLayerByIndex(i)
        if lyr.GetGeomType() == ogr.wkbNone or (only and lyr.GetName() not in only):
            continue
        srs = lyr.GetSpatialRef()
        if srs is not None:
            srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
        if target_srs is None:
            target_srs = srs
        transform = None
        if srs is not None and target_srs is not None and not srs.IsSame(target_srs):
            transform = osr.CoordinateTransformation(srs, target_srs)
        parts = {"point": [], "line": [], "polygon": []}
        for feat in lyr:
            geom = feat.GetGeometryRef()
            if geom is None:
                continue
            if transform is not None:
                geom = geom.Clone()
                geom.Transform(transform)
            for kind, data in flatten(geom):
                parts[kind].append(data)
        layers.append((lyr.GetName(), parts))
    return layers


def is_geographic(path):
    """True if the first geometry layer uses a lon/lat CRS."""
    ds = ogr.Open(path)
    for lyr in ds:
        if lyr.GetGeomType() != ogr.wkbNone:
            srs = lyr.GetSpatialRef()
            return bool(srs and srs.IsGeographic())
    return False


def render(layers, out, size, padding, legend, background, label=None, geographic=False):
    fig = plt.figure(figsize=(size / 100, size / 100), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    fig.patch.set_facecolor(background)

    draws, xs, ys = [], [], []
    for idx, (name, parts) in enumerate(layers):
        color = COLORS[idx % len(COLORS)]
        for kind, items in parts.items():
            if items:
                draws.append((DRAW_ORDER[kind], idx, kind, items, color, name))
    if not draws:
        sys.exit("No geometries found to render.")

    labelled = set()
    for _, idx, kind, items, color, name in sorted(draws, key=lambda d: (d[0], d[1])):
        legend_label = name if idx not in labelled else None
        labelled.add(idx)
        if kind == "polygon":
            paths = [polygon_path(r) for r in items]
            ax.add_collection(PatchCollection([PathPatch(p) for p in paths], facecolor=color, alpha=0.35,
                                              edgecolor=color, linewidth=0.8, label=legend_label))
            for r in items:
                xs += [p[0] for p in r[0]]; ys += [p[1] for p in r[0]]
        elif kind == "line":
            ax.add_collection(LineCollection(items, colors=color, linewidths=1.0, label=legend_label))
            for ln in items:
                xs += [p[0] for p in ln]; ys += [p[1] for p in ln]
        else:
            ax.scatter([p[0] for p in items], [p[1] for p in items], s=9, color=color,
                       edgecolors="white", linewidths=0.4, zorder=3, label=legend_label)
            xs += [p[0] for p in items]; ys += [p[1] for p in items]

    # Square view around the data extent with equal ground scale. For lon/lat data one degree of longitude is
    # shorter than one degree of latitude, so x is scaled by cos(latitude).
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    k = math.cos(math.radians(cy)) if geographic else 1.0
    half = max((max(xs) - min(xs)) * k, max(ys) - min(ys), 1e-9) / 2 * (1 + padding)
    ax.set_xlim(cx - half / k, cx + half / k)
    ax.set_ylim(cy - half, cy + half)
    ax.set_aspect(1 / k)
    if legend:
        ax.legend(loc="lower right", fontsize=6, framealpha=0.8)
    if label:
        ax.text(0.015, 0.985, label, transform=ax.transAxes, ha="left", va="top", fontsize=6.5,
                color="#444444", bbox=dict(boxstyle="round,pad=0.25", fc="white", ec="#999999", alpha=0.85))
    fig.savefig(out, dpi=100, facecolor=fig.get_facecolor())
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("gpkg", help="input GeoPackage")
    ap.add_argument("-o", "--output", help="output PNG (default: <input>.png)")
    ap.add_argument("-s", "--size", type=int, default=400, help="width and height in pixels (default 400)")
    ap.add_argument("-l", "--layers", nargs="+", help="only render these layers")
    ap.add_argument("--padding", type=float, default=0.05, help="extra margin around the data (default 0.05)")
    ap.add_argument("--legend", action="store_true", help="show a legend with layer names")
    ap.add_argument("--background", default="white", help="background colour, e.g. 'white' or 'none'")
    ap.add_argument("--label", help="text stamped in the top-left corner, e.g. 'Synthetic preview'")
    args = ap.parse_args()

    out = args.output or os.path.splitext(args.gpkg)[0] + ".png"
    render(read_layers(args.gpkg, args.layers), out, args.size, args.padding, args.legend, args.background,
           args.label, is_geographic(args.gpkg))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
