"""Render all geometry layers of a GeoPackage (or any OGR vector file) to a small PNG preview (default 400x400 px).

    uv run render-preview data.gpkg [-o out.png] [--legend] [--label "Synthetic preview"]
"""
import argparse
import math
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pyogrio
import shapely
from matplotlib.collections import LineCollection, PatchCollection
from matplotlib.colors import to_hex
from matplotlib.lines import Line2D
from matplotlib.patches import PathPatch
from matplotlib.path import Path
from pyproj import CRS, Transformer

COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b", "#e377c2", "#17becf"]
DRAW_ORDER = {"polygon": 0, "line": 1, "point": 2}
COLORMAPS = set(plt.colormaps())


def color_map_style(values, field, palette):
    """Return a browser-usable color ramp with the exact range and sampled Matplotlib palette."""
    numbers = np.asarray(values, dtype=float)
    numbers = numbers[np.isfinite(numbers)]
    if not len(numbers):
        return None
    cmap = plt.get_cmap(palette)
    return {"type": "numeric", "color_by": field, "palette": palette,
            "min": float(numbers.min()), "max": float(numbers.max()),
            "colors": [to_hex(cmap(i / 255)) for i in range(256)]}


def categorical_color_style(values, field, palette):
    """Assign stable, distinct palette colours to the observed categorical values."""
    categories = sorted({value for value in values if value is not None}, key=str)
    if not categories:
        return None
    cmap = plt.get_cmap(palette)
    if hasattr(cmap, "colors") and len(cmap.colors) >= len(categories):
        colors = [to_hex(color) for color in cmap.colors[:len(categories)]]
    else:
        colors = [to_hex(cmap((i + 0.5) / len(categories))) for i in range(len(categories))]
    return {"type": "categorical", "color_by": field, "palette": palette,
            "categories": [{"value": value, "color": color} for value, color in zip(categories, colors)]}


def flatten(geom):
    """Yield simple 2D parts as ('point'|'line'|'polygon', data)."""
    if geom is None or geom.is_empty:
        return
    kind = geom.geom_type
    if kind == "Point":
        yield "point", (geom.x, geom.y)
    elif kind in ("LineString", "LinearRing"):
        yield "line", [tuple(c[:2]) for c in geom.coords]
    elif kind == "Polygon":
        rings = [[tuple(c[:2]) for c in r.coords] for r in [geom.exterior, *geom.interiors] if not r.is_empty]
        if rings:
            yield "polygon", rings
    else:  # Multi*, GeometryCollection
        for part in geom.geoms:
            yield from flatten(part)


def polygon_path(rings):
    verts, codes = [], []
    for ring in rings:
        verts += ring
        codes += [Path.MOVETO] + [Path.LINETO] * (len(ring) - 2) + [Path.CLOSEPOLY]
    return Path(verts, codes)


def transform_geom(geom, transformer):
    """Apply a pyproj transformer (always_xy) to a shapely geometry, keeping Z if present."""
    def fn(coords):
        return np.column_stack(transformer.transform(*coords.T))
    return shapely.transform(geom, fn, include_z=shapely.has_z(geom))


def spatial_layers(path):
    return [str(name) for name, gtype in pyogrio.list_layers(path) if gtype is not None]


def layer_crs(path, layer):
    crs = pyogrio.read_info(path, layer=layer).get("crs")
    return CRS.from_user_input(crs) if crs else None


def read_layers(path, only=None, styles=None):
    target, layers = None, []
    styles = styles or {}
    for name in spatial_layers(path):
        if only and name not in only:
            continue
        crs = layer_crs(path, name)
        target = target or crs
        transformer = None
        if crs is not None and target is not None and crs != target:
            transformer = Transformer.from_crs(crs, target, always_xy=True)
        meta, _, wkb, data = pyogrio.raw.read(path, layer=name, read_geometry=True)
        style = styles.get(name)
        values = None
        if style:
            fields = list(meta["fields"])
            if style["color_by"] not in fields:
                raise ValueError(f"{name}: render.color_by field {style['color_by']!r} is missing")
            values = data[fields.index(style["color_by"])]
        parts = {"point": [], "line": [], "polygon": []}
        values_by_kind = {"point": [], "polygon": []}
        for i, geom in enumerate(shapely.from_wkb(wkb)):
            if geom is None:
                continue
            if transformer is not None:
                geom = transform_geom(geom, transformer)
            for kind, data in flatten(geom):
                parts[kind].append(data)
                if kind in values_by_kind and values is not None:
                    values_by_kind[kind].append(values[i])
        layers.append((name, parts, values_by_kind if values is not None else None, style))
    return layers


def is_geographic(path):
    """True if the first geometry layer uses a lon/lat CRS."""
    for name in spatial_layers(path):
        crs = layer_crs(path, name)
        return bool(crs and crs.is_geographic)
    return False


def render(layers, out, size, padding, legend, background, label=None, geographic=False):
    fig = plt.figure(figsize=(size / 100, size / 100), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_axis_off()
    fig.patch.set_facecolor(background)

    draws, xs, ys = [], [], []
    for idx, layer in enumerate(layers):
        name, parts = layer[:2]
        feature_values = layer[2] if len(layer) > 2 else None
        style = layer[3] if len(layer) > 3 else None
        color = COLORS[idx % len(COLORS)]
        for kind, items in parts.items():
            if items:
                draws.append((DRAW_ORDER[kind], idx, kind, items, color, name, feature_values, style))
    if not draws:
        sys.exit("No geometries found to render.")

    labelled = set()
    colorbar_count = 0
    category_legend, category_legend_title = None, None
    for _, idx, kind, items, color, name, feature_values, style in sorted(draws, key=lambda d: (d[0], d[1])):
        legend_label = name if idx not in labelled else None
        labelled.add(idx)
        if kind == "polygon":
            paths = [polygon_path(r) for r in items]
            patches = [PathPatch(p) for p in paths]
            polygon_values = feature_values.get("polygon") if feature_values else None
            if polygon_values is not None:
                values = np.asarray(polygon_values, dtype=float)
                valid = np.isfinite(values)
                if valid.any():
                    cmap = plt.get_cmap(style.get("palette", "YlOrRd")).copy()
                    cmap.set_bad("#d9d9d9")
                    norm = plt.Normalize(float(values[valid].min()), float(values[valid].max()))
                    ax.add_collection(PatchCollection(patches, facecolor=cmap(norm(np.ma.masked_invalid(values))),
                                                      alpha=0.95, edgecolor="#555555", linewidth=0.45,
                                                      label=legend_label))
                    mapper = plt.cm.ScalarMappable(norm=norm, cmap=cmap)
                    mapper.set_array([])
                    cax = ax.inset_axes([0.06, 0.045 + 0.06 * colorbar_count, 0.42, 0.035])
                    cb = fig.colorbar(mapper, cax=cax, orientation="horizontal")
                    cb.set_label(style["color_by"], fontsize=6)
                    cb.ax.tick_params(labelsize=5, length=1)
                    colorbar_count += 1
                else:
                    ax.add_collection(PatchCollection(patches, facecolor="#d9d9d9", alpha=0.95,
                                                      edgecolor="#555555", linewidth=0.45,
                                                      label=legend_label))
            else:
                ax.add_collection(PatchCollection(patches, facecolor=color, alpha=0.35,
                                                  edgecolor=color, linewidth=0.8, label=legend_label))
            for r in items:
                xs += [p[0] for p in r[0]]; ys += [p[1] for p in r[0]]
        elif kind == "line":
            ax.add_collection(LineCollection(items, colors=color, linewidths=1.0, label=legend_label))
            for ln in items:
                xs += [p[0] for p in ln]; ys += [p[1] for p in ln]
        else:
            point_values = feature_values.get("point") if feature_values else None
            if point_values is not None and style and style.get("type") == "categorical":
                category_colors = {str(c["value"]): c["color"] for c in style["categories"]}
                point_colors = [category_colors.get(str(value), "#d9d9d9") for value in point_values]
                category_legend = [
                    Line2D([], [], marker="o", linestyle="none", markersize=4,
                           markerfacecolor=c["color"], markeredgecolor="white", label=str(c["value"]))
                    for c in style["categories"]
                ]
                category_legend_title = style["color_by"]
            else:
                point_colors = color
            marker_size = 16 if style and style.get("type") == "categorical" else 9
            ax.scatter([p[0] for p in items], [p[1] for p in items], s=marker_size, color=point_colors,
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
    if category_legend:
        ax.legend(handles=category_legend, title=category_legend_title, loc="lower right",
                  fontsize=5.5, title_fontsize=6, framealpha=0.85)
    elif legend:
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
