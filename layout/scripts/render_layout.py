#!/usr/bin/env python3
"""
Direct GDSII Multi-Layer Floorplan & Layout Preview PNG Renderer.
Reads binary GDSII geometry via gdstk (falling back to verify_gds_drc parser),
and renders color-coded SkyWater 130nm silicon layers + pin/macro callouts.
"""

import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as patches
from matplotlib.collections import PolyCollection, PatchCollection

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)


LAYER_STYLE = [
    (64,  "NWELL",   "#0f766e", 0.22, 1),
    (65,  "DIFF",    "#16a34a", 0.45, 2),
    (66,  "POLY",    "#dc2626", 0.65, 3),
    (68,  "METAL1",  "#2563eb", 0.72, 4),
    (70,  "METAL2",  "#06b6d4", 0.75, 5),
    (72,  "METAL3",  "#34d399", 0.80, 6),
    (74,  "METAL4",  "#f59e0b", 0.85, 7),
    (76,  "METAL5",  "#f97316", 0.90, 8),
    (125, "ESD",     "#a855f7", 0.40, 9),
    (108, "PAD/PIN", "#f43f5e", 0.88, 10),
]


def _load_with_gdstk(gds_path):
    import gdstk
    lib = gdstk.read_gds(gds_path)
    top = lib.top_level()[0]
    polys_by_layer = {}
    for p in top.get_polygons():
        polys_by_layer.setdefault(p.layer, []).append(p.points)
    labels = [(lb.text, lb.layer, lb.origin[0], lb.origin[1]) for lb in top.labels]
    return top.name, polys_by_layer, labels


def _load_fallback(gds_path):
    from verify_gds_drc import parse_gds_stream, flatten_structure
    structs = parse_gds_stream(gds_path)
    tname, _, boxes, lbls = flatten_structure(structs)
    polys = {}
    for lyr, bs in boxes.items():
        polys[lyr] = [[(x1/1000.0, y1/1000.0), (x2/1000.0, y1/1000.0), (x2/1000.0, y2/1000.0), (x1/1000.0, y2/1000.0)] for x1, y1, x2, y2 in bs]
    um_lbls = [(t, l, x/1000.0, y/1000.0) for t, l, x, y in lbls]
    return tname, polys, um_lbls


def render_gds_preview(gds_path, png_path, title_prefix="SkyWater 130nm Layout"):
    try:
        top_name, polys_by_layer, labels = _load_with_gdstk(gds_path)
    except Exception:
        top_name, polys_by_layer, labels = _load_fallback(gds_path)

    die_polys = polys_by_layer.get(235) or polys_by_layer.get(100)
    if die_polys:
        pts = die_polys[0]
        x1, y1 = min(p[0] for p in pts), min(p[1] for p in pts)
        x2, y2 = max(p[0] for p in pts), max(p[1] for p in pts)
    else:
        all_pts = [pt for lst in polys_by_layer.values() for poly in lst for pt in poly]
        x1, y1 = min(p[0] for p in all_pts), min(p[1] for p in all_pts)
        x2, y2 = max(p[0] for p in all_pts), max(p[1] for p in all_pts)

    w_um = x2 - x1
    h_um = y2 - y1

    fig, ax = plt.subplots(figsize=(10, 9), dpi=180, facecolor="#090d16")
    ax.set_facecolor("#0b1120")

    legend_handles = []
    total_shapes = sum(len(v) for v in polys_by_layer.values())

    for lyr, lname, color, alpha, zorder in LAYER_STYLE:
        pts_list = polys_by_layer.get(lyr, [])
        if not pts_list:
            continue
        # Subsample only ultra-dense base layers (>10000 boxes) cleanly using uniform stride
        step = max(1, len(pts_list) // 9000) if lyr in (64, 65, 66, 67, 68) else 1
        sampled = pts_list[::step]
        coll = PolyCollection(sampled, facecolors=color, edgecolors="none", alpha=alpha, zorder=zorder)
        ax.add_collection(coll)
        legend_handles.append(patches.Patch(facecolor=color, alpha=min(1.0, alpha + 0.15), label=f"L{lyr} {lname} ({len(pts_list):,})"))

    # Die outline
    rect = patches.Rectangle((x1, y1), w_um, h_um, linewidth=2.0, edgecolor="#38bdf8", facecolor="none", linestyle="--", zorder=12)
    ax.add_patch(rect)

    # Render GDS TEXT pin/macro labels cleanly without crowding
    macro_lbls = [lb for lb in labels if lb[1] in (74, 76)]
    pin_lbls = [lb for lb in labels if lb[1] in (108, 70, 72)]
    for txt, _, lx, ly in macro_lbls[:24]:
        short_t = txt.split("\n")[0]
        ax.text(lx, ly, short_t, color="#f8fafc", fontsize=7.5, fontweight="bold",
                ha="center", va="center", zorder=15,
                bbox=dict(boxstyle="round,pad=0.22", facecolor="#0f172a", edgecolor="#38bdf8", alpha=0.88, linewidth=0.9))

    mid_x, mid_y = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    for txt, _, lx, ly in pin_lbls:
        if txt.startswith("NC_PAD_"):
            continue
        # Place pin label cleanly oriented along its edge
        dx, dy = abs(lx - mid_x) / max(1.0, w_um), abs(ly - mid_y) / max(1.0, h_um)
        rot = 90 if dy >= dx else 0
        ax.text(lx, ly, txt[:15], color="#fef08a", fontsize=4.8, ha="center", va="center", rotation=rot, zorder=16,
                bbox=dict(boxstyle="square,pad=0.08", facecolor="#0f172a", edgecolor="none", alpha=0.82))

    pad_m = max(w_um, h_um) * 0.04
    ax.set_xlim(x1 - pad_m, x2 + pad_m)
    ax.set_ylim(y1 - pad_m, y2 + pad_m)
    ax.set_aspect("equal")
    ax.tick_params(colors="#94a3b8", labelsize=8)
    ax.set_xlabel("X Coordinate (um)", color="#cbd5e1", fontsize=9)
    ax.set_ylabel("Y Coordinate (um)", color="#cbd5e1", fontsize=9)
    ax.set_title(
        f"{title_prefix}: {top_name} | {w_um:.1f} x {h_um:.1f} um | {total_shapes:,} Shapes | {len(labels)} Labels",
        color="#f1f5f9", fontsize=11, fontweight="bold", pad=12,
    )
    if legend_handles:
        ax.legend(handles=legend_handles, loc="upper left", bbox_to_anchor=(1.01, 1.0),
                  facecolor="#0f172a", edgecolor="#334155", labelcolor="#e2e8f0", fontsize=7.5, title="GDSII Layers", title_fontsize=8.5)
    plt.tight_layout()
    os.makedirs(os.path.dirname(png_path), exist_ok=True)
    plt.savefig(png_path, facecolor=fig.get_facecolor(), dpi=180)
    plt.close(fig)
    print(f"[SUCCESS] Rendered GDSII preview: {png_path}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python render_layout.py <input.gds> <output.png> [title]")
        sys.exit(2)
    render_gds_preview(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "SkyWater 130nm Layout")
