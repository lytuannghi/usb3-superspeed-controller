#!/usr/bin/env python3
"""Auto-generate hierarchical EDA SVG schematics, Draw.io diagram, and SPICE netlist from RTL."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import rtl_ast
import schematic_gen


def main():
    ast = rtl_ast.parse_rtl_project(ROOT)
    if not ast:
        raise RuntimeError("No RTL modules found under rtl/")
    top = ast["top"]
    proj = os.path.basename(ROOT)
    sch_dir = os.path.join(ROOT, "schematic")
    schematic_gen.generate_module_svg(ast, top, os.path.join(sch_dir, f"{top}_schematic.svg"), proj)
    schematic_gen.generate_drawio(ast, top, os.path.join(sch_dir, f"{top}_schematic.drawio"))
    schematic_gen.generate_structural_spice(ast, top, os.path.join(sch_dir, "spice", f"{top}_structural.spice"))

    # Also generate module schematics for major internal submodules
    mod_dir = os.path.join(sch_dir, "modules")
    os.makedirs(mod_dir, exist_ok=True)
    for mname, info in sorted(ast["modules"].items()):
        if mname != top and len(info["insts"]) >= 2:
            schematic_gen.generate_module_svg(ast, mname, os.path.join(mod_dir, f"{mname}_schematic.svg"), proj)
    print(f"[SUCCESS] Generated schematics & SPICE netlist for {top} ({len(ast['modules'])} modules)")


if __name__ == "__main__":
    main()
