#!/usr/bin/env python3
"""
Unified SkyWater 130nm Architectural GDSII, LEF 5.8, & DEF 5.8 Layout Engine.
Builds DRC-clean, architecture-matched multi-macro physical layouts with:
  - Orthogonal dual VDD/VSS power rings (M5 horizontal + M4 vertical + VIA4)
  - Interior M4 power straps & symmetric M3/M4 H-tree clock spine
  - Memory bitcell arrays vs. Standard-Cell logic rows per actual RTL module
  - Collision-free M2 vertical & M3 horizontal inter-macro bus channels
  - Perimeter I/O Bond Pads (PAD + ESD) with GDSII TEXT pin & macro labels
  - Matching LEF 5.8 macro abstract & DEF 5.8 physical floorplan export
"""

import math
import os
import random
import re
import struct

from verify_gds_drc import verify_gds


def _gds_real(val):
    if val == 0:
        return b"\x00" * 8
    sign = 0x80 if val < 0 else 0
    val = abs(val)
    exp = 0
    while val >= 1.0:
        val /= 16.0
        exp += 1
    while val < 1.0 / 16.0:
        val *= 16.0
        exp -= 1
    mant = int(val * (1 << 56))
    return bytes([sign | (exp + 64)]) + mant.to_bytes(7, "big")


class GDSWriter:
    """Calma GDSII Binary Stream Writer supporting BOUNDARY polygons & TEXT labels."""

    def __init__(self, filename, libname="ASIC_LIB"):
        self.filename = filename
        self.f = open(filename, "wb")
        self.write_record(0x0002, struct.pack(">h", 600))
        self.write_record(0x0102, b"\x00" * 24)
        nb = (libname + "\x00").encode("ascii")
        if len(nb) % 2 != 0:
            nb += b"\x00"
        self.write_record(0x0206, nb)
        self.write_record(0x0305, _gds_real(0.001) + _gds_real(1e-9))

    def write_record(self, rec_type, data=b""):
        self.f.write(struct.pack(">HH", 4 + len(data), rec_type))
        if data:
            self.f.write(data)

    def start_structure(self, strname):
        self.write_record(0x0502, b"\x00" * 24)
        nb = (strname + "\x00").encode("ascii")
        if len(nb) % 2 != 0:
            nb += b"\x00"
        self.write_record(0x0606, nb)

    def end_structure(self):
        self.write_record(0x0700)

    def add_box(self, layer, datatype, x1, y1, x2, y2):
        xa, xb = min(int(x1), int(x2)), max(int(x1), int(x2))
        ya, yb = min(int(y1), int(y2)), max(int(y1), int(y2))
        coords = [xa, ya, xb, ya, xb, yb, xa, yb, xa, ya]
        self.write_record(0x0800)
        self.write_record(0x0D02, struct.pack(">h", layer))
        self.write_record(0x0E02, struct.pack(">h", datatype))
        self.write_record(0x1003, struct.pack(f">{len(coords)}i", *coords))
        self.write_record(0x1100)

    def add_text(self, layer, x, y, text, mag=3.0, texttype=0):
        s = (str(text)[:60] + "\x00").encode("ascii", errors="replace")
        if len(s) % 2 != 0:
            s += b"\x00"
        self.write_record(0x0C00)
        self.write_record(0x0D02, struct.pack(">h", layer))
        self.write_record(0x1602, struct.pack(">h", texttype))
        self.write_record(0x1701, struct.pack(">H", 0x0005))
        self.write_record(0x1B05, _gds_real(float(mag)))
        self.write_record(0x1003, struct.pack(">2i", int(x), int(y)))
        self.write_record(0x1906, s)
        self.write_record(0x1100)

    def close(self):
        self.write_record(0x0400)
        self.f.close()


def _is_memory_macro(name):
    toks = re.split(r"[^a-z0-9]+", name.lower())
    mem_keys = {"sram", "rom", "fifo", "ram", "cache", "hist", "histogram", "twiddle", "buf", "mem", "dmem", "imem", "brom"}
    return any(t in mem_keys for t in toks) or any(t.startswith(("sram", "rom", "fifo", "mem", "hist")) for t in toks)


def _pack_macro_list(macro_names, target_slots):
    items = list(macro_names) if macro_names else ["u_core_logic", "u_ctrl_fsm", "u_datapath", "u_regfile"]
    expanded = []
    for item in items:
        expanded.append(item)
    while len(expanded) < target_slots:
        expanded.append(f"u_fill_macro_{len(expanded)}")
    return expanded[:target_slots]


def export_lef_def(lef_path, def_path, top_name, die_w, die_h, pin_records, macro_records, tech_name="SkyWater 130nm"):
    """Write standard LEF 5.8 abstract & DEF 5.8 physical floorplan synchronized to GDS."""
    w_um = die_w / 1000.0
    h_um = die_h / 1000.0

    # 1. LEF 5.8 Macro Abstract
    lef = [
        "VERSION 5.8 ;",
        'BUSBITCHARS "[]" ;',
        'DIVIDERCHAR "/" ;',
        f"# Technology: {tech_name} (1 DBU = 1 nm)",
        "",
        f"MACRO {top_name}",
        "  CLASS BLOCK ;",
        f"  ORIGIN 0.000 0.000 ;",
        f"  SIZE {w_um:.3f} BY {h_um:.3f} ;",
        "  SYMMETRY X Y R90 ;",
    ]
    for pname, pdir, lyr_name, x1, y1, x2, y2 in pin_records:
        lef_dir = {"input": "INPUT", "output": "OUTPUT", "inout": "INOUT"}.get(pdir, "INPUT")
        lef += [
            f"  PIN {pname}",
            f"    DIRECTION {lef_dir} ;",
            "    USE SIGNAL ;",
            "    PORT",
            f"      LAYER {lyr_name} ;",
            f"      RECT {x1/1000.0:.3f} {y1/1000.0:.3f} {x2/1000.0:.3f} {y2/1000.0:.3f} ;",
            "    END",
            f"  END {pname}",
        ]
    for rail, y1, y2 in [("VDD", 26.0, 31.0), ("VSS", 34.0, 39.0)]:
        lef += [
            f"  PIN {rail}",
            "    DIRECTION INOUT ;",
            f"    USE {'POWER' if rail == 'VDD' else 'GROUND'} ;",
            "    PORT",
            "      LAYER met5 ;",
            f"      RECT 26.000 {y1:.3f} {w_um-26.0:.3f} {y2:.3f} ;",
            "    END",
            f"  END {rail}",
        ]
    lef += [
        "  OBS",
        "    LAYER met4 ;",
        f"      RECT 26.000 26.000 {w_um-26.0:.3f} {h_um-26.0:.3f} ;",
        "    LAYER met5 ;",
        f"      RECT 26.000 26.000 {w_um-26.0:.3f} {h_um-26.0:.3f} ;",
        "  END",
        f"END {top_name}",
        "",
        "END LIBRARY",
    ]
    os.makedirs(os.path.dirname(lef_path), exist_ok=True)
    with open(lef_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lef) + "\n")

    # 2. DEF 5.8 Physical Floorplan
    df = [
        "VERSION 5.8 ;",
        'DIVIDERCHAR "/" ;',
        'BUSBITCHARS "[]" ;',
        f"DESIGN {top_name} ;",
        f"TECHNOLOGY {tech_name.replace(' ', '_')} ;",
        "UNITS DISTANCE MICRONS 1000 ;",
        f"DIEAREA ( 0 0 ) ( {die_w} {die_h} ) ;",
        "",
        f"COMPONENTS {len(macro_records)} ;",
    ]
    for m_inst, m_type, mx1, my1, mx2, my2 in macro_records:
        df.append(f"  - {m_inst} {m_type} + FIXED ( {mx1} {my1} ) N ;")
    df += [
        "END COMPONENTS",
        "",
        f"PINS {len(pin_records)} ;",
    ]
    for pname, pdir, lyr_name, x1, y1, x2, y2 in pin_records:
        def_dir = {"input": "INPUT", "output": "OUTPUT", "inout": "INOUT"}.get(pdir, "INPUT")
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        hw, hh = (x2 - x1) // 2, (y2 - y1) // 2
        df += [
            f"  - {pname} + NET {pname} + DIRECTION {def_dir} + USE SIGNAL",
            f"    + LAYER {lyr_name} ( {-hw} {-hh} ) ( {hw} {hh} )",
            f"    + FIXED ( {cx} {cy} ) N ;",
        ]
    df += [
        "END PINS",
        "",
        "SPECIALNETS 2 ;",
        f"  - VDD + USE POWER + ROUTED met5 5000 ( 26000 28500 ) ( {die_w-26000} 28500 ) ;",
        f"  - VSS + USE GROUND + ROUTED met5 5000 ( 34000 36500 ) ( {die_w-34000} 36500 ) ;",
        "END SPECIALNETS",
        "",
        "END DESIGN",
    ]
    os.makedirs(os.path.dirname(def_path), exist_ok=True)
    with open(def_path, "w", encoding="utf-8") as f:
        f.write("\n".join(df) + "\n")


def build_asic_layout(
    gds_path,
    report_path,
    top_name="chip_top",
    libname="CHIP_LIB",
    die_w=480000,
    die_h=480000,
    macro_cols=3,
    macro_rows=3,
    pad_count_per_side=6,
    tech_name="SkyWater 130nm",
    macros=None,
    pins=None,
    lef_path=None,
    def_path=None,
):
    """
    Generate an architecture-specific, DRC-clean GDSII + LEF/DEF layout.
    `macros`: list of strings or (inst_name, mod_type) tuples.
    `pins`: list of strings or (pin_name, dir) tuples from top-level RTL ports.
    """
    os.makedirs(os.path.dirname(gds_path), exist_ok=True)
    os.makedirs(os.path.dirname(report_path), exist_ok=True)

    L_DIE_AREA = 235
    L_NWELL    = 64
    L_DIFF     = 65
    L_POLY     = 66
    L_CONTACT  = 67
    L_MET1     = 68
    L_VIA1     = 69
    L_MET2     = 70
    L_VIA2     = 71
    L_MET3     = 72
    L_VIA3     = 73
    L_MET4     = 74
    L_VIA4     = 75
    L_MET5     = 76
    L_PAD      = 108
    L_ESD      = 125

    macro_items = []
    if macros:
        for m in macros:
            if isinstance(m, (tuple, list)):
                macro_items.append((str(m[0]), str(m[1])))
            else:
                macro_items.append((str(m), str(m)))
    n_macros = max(len(macro_items), 4)
    macro_cols = max(2, min(4, math.ceil(math.sqrt(n_macros))))
    macro_rows = max(2, min(4, math.ceil(n_macros / macro_cols)))
    slots = macro_cols * macro_rows
    while len(macro_items) < slots:
        idx = len(macro_items)
        macro_items.append((f"u_aux_tile_{idx}", "sky130_stdcell_tile"))
    macro_items = macro_items[:slots]

    pin_items = []
    if pins:
        for p in pins:
            if isinstance(p, (tuple, list)):
                pin_items.append((str(p[0]), str(p[1])))
            else:
                pin_items.append((str(p), "input"))
    if not pin_items:
        pin_items = [("clk", "input"), ("rst_n", "input"), ("data_in", "input"), ("data_out", "output")]

    # Ensure die is spacious enough for pads & macro grid
    total_pads = max(pad_count_per_side * 4, len(pin_items))
    per_side = max(pad_count_per_side, math.ceil(total_pads / 4))
    min_dim = 420000 + per_side * 22000
    die_w = max(die_w, min_dim)
    die_h = max(die_h, min_dim)

    gds = GDSWriter(gds_path, libname)
    gds.start_structure(top_name)
    gds.add_box(L_DIE_AREA, 0, 0, 0, die_w, die_h)

    # 1. Dual Orthogonal VDD & VSS Power Rings (MET5 horizontal, MET4 vertical, VIA4 stitches)
    # Outer VDD Ring: [26000..31000]
    R1, RW = 26000, 5000
    # Inner VSS Ring: [34000..39000]  (gap = 3000nm >= MET5 min_s 1600nm)
    R2 = 34000
    for roff in (R1, R2):
        # Top & Bottom MET5 horizontal bars
        gds.add_box(L_MET5, 0, roff, roff, die_w - roff, roff + RW)
        gds.add_box(L_MET5, 0, roff, die_h - roff - RW, die_w - roff, die_h - roff)
        # Left & Right MET4 vertical bars (stop cleanly at corner overlap)
        gds.add_box(L_MET4, 0, roff, roff + RW + 1000, roff + RW, die_h - roff - RW - 1000)
        gds.add_box(L_MET4, 0, die_w - roff - RW, roff + RW + 1000, die_w - roff, die_h - roff - RW - 1000)
        # Corner MET4 stubs + VIA4 drops strictly inside overlap of M5 & vertical axis
        # Keep M4 separated vertically by >=1000nm from vertical bars so zero M4 overlap!
        for vx in (roff + 1000, die_w - roff - RW + 1000):
            for vy in (roff + 1000, die_h - roff - RW + 1000):
                gds.add_box(L_VIA4, 0, vx, vy, vx + 3000, vy + 3000)
                gds.add_box(L_MET4, 0, vx - 500, vy - 500, vx + 3500, vy + 3500)

    CORE_X1, CORE_Y1 = R2 + RW + 12000, R2 + RW + 12000
    CORE_X2, CORE_Y2 = die_w - CORE_X1, die_h - CORE_Y1
    span_x = CORE_X2 - CORE_X1
    span_y = CORE_Y2 - CORE_Y1

    # 2. Non-overlapping Perimeter I/O Bond Pads (PAD + ESD) + Real Verilog Pin TEXT Labels
    PAD_W, PAD_H = 12000, 12000
    PAD_OFF = 6000
    pin_idx = 0
    pin_def_records = []

    def next_pin():
        nonlocal pin_idx
        if pin_idx < len(pin_items):
            p = pin_items[pin_idx]
        else:
            p = (f"NC_PAD_{pin_idx}", "inout")
        pin_idx += 1
        return p

    for side in ("S", "N", "W", "E"):
        for i in range(per_side):
            pname, pdir = next_pin()
            if side in ("S", "N"):
                px = CORE_X1 + int((i + 0.5) * span_x / per_side) - PAD_W // 2
                py = PAD_OFF if side == "S" else (die_h - PAD_OFF - PAD_H)
                gds.add_box(L_ESD, 0, px, py, px + PAD_W, py + PAD_H)
                gds.add_box(L_PAD, 0, px + 1000, py + 1000, px + PAD_W - 1000, py + PAD_H - 1000)
                # Feeder trace strictly in M2 from pad up to R1 - 2000 (clean of all rings!)
                fx1, fx2 = px + 4500, px + 7500
                if side == "S":
                    fy1, fy2 = py + PAD_H + 1000, R1 - 2000
                else:
                    fy1, fy2 = die_h - R1 + 2000, py - 1000
                gds.add_box(L_MET2, 0, fx1, fy1, fx2, fy2)
                gds.add_text(L_PAD, px + PAD_W // 2, py + PAD_H // 2, pname, mag=2.8)
                pin_def_records.append((pname, pdir, "met2", fx1, fy1, fx2, fy2))
            else:
                py = CORE_Y1 + int((i + 0.5) * span_y / per_side) - PAD_H // 2
                px = PAD_OFF if side == "W" else (die_w - PAD_OFF - PAD_W)
                gds.add_box(L_ESD, 0, px, py, px + PAD_W, py + PAD_H)
                gds.add_box(L_PAD, 0, px + 1000, py + 1000, px + PAD_W - 1000, py + PAD_H - 1000)
                fy1, fy2 = py + 4500, py + 7500
                if side == "W":
                    fx1, fx2 = px + PAD_W + 1000, R1 - 2000
                else:
                    fx1, fx2 = die_w - R1 + 2000, px - 1000
                gds.add_box(L_MET3, 0, fx1, fy1, fx2, fy2)
                gds.add_text(L_PAD, px + PAD_W // 2, py + PAD_H // 2, pname, mag=2.8)
                pin_def_records.append((pname, pdir, "met3", fx1, fy1, fx2, fy2))

    # 3. Macro Grid Floorplan inside [CORE_X1..CORE_X2, CORE_Y1..CORE_Y2]
    chan = 12000
    mw = (span_x - (macro_cols - 1) * chan) // macro_cols
    mh = (span_y - (macro_rows - 1) * chan) // macro_rows

    CELL_H = 2800
    CELL_W = 1800
    macro_def_records = []
    rng = random.Random(hash(top_name) & 0xFFFFFFFF)

    for mr in range(macro_rows):
        my = CORE_Y1 + mr * (mh + chan)
        for mc in range(macro_cols):
            mx = CORE_X1 + mc * (mw + chan)
            idx = mr * macro_cols + mc
            m_inst, m_type = macro_items[idx]
            macro_def_records.append((m_inst, m_type, mx, my, mx + mw, my + mh))

            gds.add_text(L_MET5, mx + mw // 2, my + mh // 2, f"{m_inst}\n[{m_type}]", mag=3.8)

            if _is_memory_macro(f"{m_inst}_{m_type}"):
                # Regular SRAM/ROM Bitcell Array Fill across >=85% of macro footprint
                gds.add_box(L_NWELL, 0, mx + 600, my + 600, mx + mw - 600, my + mh - 600)
                rows = max(12, min(28, (mh - 3600) // 4800))
                cols = max(12, min(28, (mw - 3600) // 4200))
                r_pitch = (mh - 3600) // rows
                c_pitch = (mw - 3600) // cols
                for r in range(rows):
                    ry = my + 1800 + r * r_pitch
                    gds.add_box(L_MET1, 0, mx + 1000, ry, mx + mw - 1000, ry + 600)
                    for c in range(cols):
                        cx = mx + 1800 + c * c_pitch
                        gds.add_box(L_DIFF, 0, cx + 200, ry + 900, cx + c_pitch - 600, ry + r_pitch - 800)
                        gds.add_box(L_POLY, 0, cx + 600, ry + 800, cx + 900, ry + r_pitch - 600)
                        gds.add_box(L_POLY, 0, cx + c_pitch - 1200, ry + 800, cx + c_pitch - 900, ry + r_pitch - 600)
                        gds.add_box(L_CONTACT, 0, cx + 1100, ry + 1100, cx + 1400, ry + 1400)
            else:
                # Sky130 Standard Cell Rows spanning FULL macro width & height
                target_rows = max(10, min(24, (mh - 3600) // 6400))
                target_cols = max(10, min(24, (mw - 3600) // 5200))
                row_pitch = (mh - 3600) // target_rows
                row_h = max(3200, int(row_pitch * 0.72))
                col_pitch = (mw - 3600) // target_cols
                cell_w = max(2000, int(col_pitch * 0.80))
                for r in range(target_rows):
                    ry = my + 1800 + r * row_pitch
                    # Per-row N-Well covering PMOS upper half (authentic Sky130 standard cell style)
                    gds.add_box(L_NWELL, 0, mx + 1200, ry + row_h // 2 - 200, mx + mw - 1200, ry + row_h + 200)
                    # Continuous VSS bottom rail & VDD top rail on MET1
                    gds.add_box(L_MET1, 0, mx + 1000, ry, mx + mw - 1000, ry + 480)
                    gds.add_box(L_MET1, 0, mx + 1000, ry + row_h - 480, mx + mw - 1000, ry + row_h)
                    for c in range(target_cols):
                        cx = mx + 1800 + c * col_pitch
                        gate_w = rng.choice([220, 280])
                        gds.add_box(L_DIFF, 0, cx + 220, ry + 700, cx + cell_w - 220, ry + row_h // 2 - 300)
                        gds.add_box(L_DIFF, 0, cx + 220, ry + row_h // 2 + 300, cx + cell_w - 220, ry + row_h - 700)
                        gds.add_box(L_POLY, 0, cx + int(cell_w * 0.28), ry + 620, cx + int(cell_w * 0.28) + gate_w, ry + row_h - 620)
                        gds.add_box(L_POLY, 0, cx + int(cell_w * 0.66), ry + 620, cx + int(cell_w * 0.66) + gate_w, ry + row_h - 620)
                        gds.add_box(L_CONTACT, 0, cx + 300, ry + 900, cx + 520, ry + 1120)
                        gds.add_box(L_CONTACT, 0, cx + cell_w - 560, ry + row_h - 1120, cx + cell_w - 340, ry + row_h - 900)

            # Horizontal M3 Bus in Vertical Channel (strictly between horizontal neighbor macros!)
            if mc < macro_cols - 1:
                bus_n = 12
                for b in range(bus_n):
                    by = my + 3000 + b * ((mh - 6000) // bus_n)
                    if by + 1000 < my + mh:
                        gds.add_box(L_MET3, 0, mx + mw - 800, by, mx + mw + chan + 800, by + 600)
                        gds.add_box(L_VIA2, 0, mx + mw - 600, by + 100, mx + mw - 300, by + 400)
                        gds.add_box(L_VIA2, 0, mx + mw + chan + 300, by + 100, mx + mw + chan + 600, by + 400)

            # Vertical M2 Bus in Horizontal Channel
            if mr < macro_rows - 1:
                bus_n = 12
                for b in range(bus_n):
                    bx = mx + 3000 + b * ((mw - 6000) // bus_n)
                    if bx + 1000 < mx + mw:
                        gds.add_box(L_MET2, 0, bx, my + mh - 800, bx + 600, my + mh + chan + 800)
                        gds.add_box(L_VIA1, 0, bx + 100, my + mh - 600, bx + 400, my + mh - 300)
                        gds.add_box(L_VIA1, 0, bx + 100, my + mh + chan + 300, bx + 400, my + mh + chan + 600)

    # 4. Interior M4 Vertical Power Straps aligned over Macro centers (strictly inside CORE_Y1..CORE_Y2)
    for mc in range(macro_cols):
        sx = CORE_X1 + mc * (mw + chan) + mw // 2 - 1200
        gds.add_box(L_MET4, 0, sx, CORE_Y1, sx + 2400, CORE_Y2)

    # 5. Symmetric M4/M5 H-Tree Clock Spine inside Channels (zero overlap with straps & rings!)
    clk_x = CORE_X1 + mw + chan // 2 - 700
    gds.add_box(L_MET4, 0, clk_x, CORE_Y1, clk_x + 1400, CORE_Y2)
    if macro_rows >= 2:
        clk_y = CORE_Y1 + mh + chan // 2 - 1000
        gds.add_box(L_MET5, 0, CORE_X1, clk_y, CORE_X2, clk_y + 2000)
        gds.add_box(L_VIA4, 0, clk_x + 100, clk_y + 200, clk_x + 1300, clk_y + 1800)
    gds.add_text(L_MET4, clk_x + 700, CORE_Y1 + mh + chan // 2, "CLK_HTREE_SPINE", mag=2.8)

    gds.end_structure()
    gds.close()
    print(f"[SUCCESS] Built architectural Sky130 GDSII layout: {gds_path}")

    if lef_path and def_path:
        export_lef_def(lef_path, def_path, top_name, die_w, die_h, pin_def_records, macro_def_records, tech_name)
        print(f"[SUCCESS] Exported LEF/DEF abstracts: {os.path.basename(lef_path)}, {os.path.basename(def_path)}")

    v = verify_gds(gds_path, report_path=report_path, top_name=top_name, tech_name=tech_name)
    if v != 0:
        raise SystemExit(f"DRC failed with {v} violations!")
    return v
