#!/usr/bin/env python3
"""
Portable SkyWater 130nm Architectural GDSII, LEF 5.8, & DEF 5.8 Builder for usb3_controller_top.
Reads actual RTL modules & ports from rtl/, builds named macro floorplan +
dual VDD/VSS power mesh + H-tree clock spine + labeled I/O bond pads,
verifies 0 DRC violations, renders layout PNG preview, and audits LVS.
"""
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
LAY_DIR = os.path.dirname(SCRIPT_DIR)
ROOT_DIR = os.path.dirname(LAY_DIR)
SCH_SCRIPTS = os.path.join(ROOT_DIR, "schematic", "scripts")
for p in (SCRIPT_DIR, SCH_SCRIPTS):
    if p not in sys.path:
        sys.path.insert(0, p)

import rtl_ast
from build_layout_engine import build_asic_layout
from render_layout import render_gds_preview
from verify_lvs import verify_lvs


def main():
    ast = rtl_ast.parse_rtl_project(ROOT_DIR, explicit_top="usb3_controller_top")
    top_mod = ast["modules"]["usb3_controller_top"]

    macros = []
    for ins in top_mod["insts"]:
        rep = ins["repeat"] if isinstance(ins["repeat"], int) else 1
        if rep == 1:
            macros.append((ins["name"], ins["type"]))
        else:
            for k in range(min(rep, 15)):
                macros.append((f"{ins['name']}_{k}", ins["type"]))
    # Include deep hierarchical children if top has <= 3 instances
    if len(macros) <= 3:
        for ins in top_mod["insts"]:
            sub = ast["modules"].get(ins["type"])
            if sub:
                for cins in sub["insts"]:
                    macros.append((cins["name"], cins["type"]))

    pins = [(p["name"], p["dir"]) for p in top_mod["ports"]]
    gds_out = os.path.join(LAY_DIR, "gds", "usb3_controller_top.gds")
    rep_out = os.path.join(LAY_DIR, "reports", "drc_report.txt")
    lef_out = os.path.join(LAY_DIR, "lef", "usb3_controller_top.lef")
    def_out = os.path.join(LAY_DIR, "def", "usb3_controller_top.def")
    png_out = os.path.join(LAY_DIR, "preview", "usb3_controller_top_layout.png")
    lvs_out = os.path.join(LAY_DIR, "reports", "lvs_report.txt")

    die_dim = max(480000, 380000 + len(pins) * 6000)
    build_asic_layout(
        gds_path=gds_out,
        report_path=rep_out,
        top_name="usb3_controller_top",
        libname="USB3_CONTROLLER_TOP_SKY130",
        die_w=die_dim,
        die_h=die_dim,
        pad_count_per_side=max(5, (len(pins) + 3) // 4),
        macros=macros,
        pins=pins,
        lef_path=lef_out,
        def_path=def_out,
    )
    render_gds_preview(gds_out, png_out, "usb3-superspeed-controller")
    if os.path.isdir(os.path.join(ROOT_DIR, "schematic", "spice")):
        lvs_rc = verify_lvs(ROOT_DIR, top_hint="usb3_controller_top", report_path=lvs_out)
        if lvs_rc != 0:
            raise SystemExit("Structural LVS check failed!")


if __name__ == "__main__":
    main()
