#!/usr/bin/env python3
"""
Unified Full-Flow Verification & Signoff Runner.
Executes:
  1. Schematic & SPICE Netlist Regeneration (schematic/scripts/generate_schematics.py)
  2. Synthesis Readiness & SDC Audit (syn/analyze_rtl.py)
  3. Verilog-2005 Strict Simulation (iverilog -Wall -g2005 + vvp)
  4. Geometric GDSII DRC Verification (verify_gds_drc.py)
  5. Schematic-vs-Layout Structural LVS Audit (verify_lvs.py)
"""

import glob
import os
import shutil
import subprocess
import sys


def find_tool(name):
    found = shutil.which(name)
    if found:
        return found
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cand = os.path.normpath(os.path.join(root, "..", "iverilog", "bin", f"{name}.exe"))
    if os.path.isfile(cand):
        return cand
    raise FileNotFoundError(f"Tool '{name}' not found in PATH.")


def run_cmd(cmd, cwd, timeout=480, check_zero_warn=False):
    print(f"[RUN] {' '.join(cmd)}")
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if r.stdout:
        print(r.stdout.rstrip())
    if r.stderr:
        print(r.stderr.rstrip(), file=sys.stderr)
    if r.returncode != 0:
        raise RuntimeError(f"Command failed (rc={r.returncode}): {' '.join(cmd)}")
    if check_zero_warn and r.stderr.strip():
        raise RuntimeError(f"Warnings detected under strict check: {r.stderr.strip()}")
    return r


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)
    os.makedirs("sim/waves", exist_ok=True)
    os.makedirs("sim/output", exist_ok=True)
    os.makedirs("output", exist_ok=True)

    # 1. Schematic & SPICE regeneration
    sch_gen = os.path.join(root, "schematic", "scripts", "generate_schematics.py")
    if os.path.exists(sch_gen):
        run_cmd([sys.executable, sch_gen], root, timeout=60)

    # 2. RTL synthesis readiness & SDC check
    syn_py = os.path.join(root, "syn", "analyze_rtl.py")
    if os.path.exists(syn_py):
        run_cmd([sys.executable, syn_py], root, timeout=30)

    # 3. Icarus Verilog Strict Compile & Simulation
    rtl_files = sorted(glob.glob(os.path.join("rtl", "**", "*.v"), recursive=True))
    phy_files = sorted(glob.glob(os.path.join("phy_model", "**", "*.v"), recursive=True))
    tb_files = sorted(glob.glob(os.path.join("tb", "**", "*.v"), recursive=True))
    if not tb_files and os.path.isdir("sim"):
        tb_files = sorted(glob.glob(os.path.join("sim", "tb_*.v")))

    if rtl_files and tb_files:
        import re as _re
        for _tf in tb_files:
            _txt = open(_tf, encoding="utf-8", errors="replace").read()
            for _dm in _re.findall(r'\$dumpfile\s*\(\s*"([^"]+)"\s*\)', _txt):
                _dp = os.path.dirname(_dm)
                if _dp:
                    os.makedirs(_dp, exist_ok=True)
        iverilog = find_tool("iverilog")
        vvp = find_tool("vvp")
        inc = []
        for sub in ("rtl", "phy_model", "tb", "sim", "firmware"):
            if os.path.isdir(sub):
                for dp, _, _ in os.walk(sub):
                    inc += ["-I", dp]
        vvp_out = os.path.join("sim", "_ci_verify.vvp")
        run_cmd([iverilog, "-Wall", "-g2005"] + inc + ["-o", vvp_out] + rtl_files + phy_files + tb_files,
                root, timeout=60, check_zero_warn=True)
        try:
            sim_res = run_cmd([vvp, vvp_out], root, timeout=480)
            for ln in sim_res.stdout.splitlines():
                if "[FAIL]" in ln:
                    raise RuntimeError(f"Testbench assertion failed: {ln}")
        finally:
            if os.path.exists(vvp_out):
                os.remove(vvp_out)

    # 4. GDSII Geometric DRC Check
    drc_script = os.path.join("layout", "scripts", "verify_gds_drc.py")
    drc_rep = os.path.join("layout", "reports", "drc_report.txt")
    if not os.path.exists(drc_script):
        drc_script = os.path.join("scripts", "verify_gds_drc.py")
        drc_rep = os.path.join("reports", "drc_report.txt")

    gds_files = sorted(glob.glob(os.path.join("**", "*.gds"), recursive=True))
    for gds_f in gds_files:
        is_main = "bitcell" not in os.path.basename(gds_f).lower()
        cmd = [sys.executable, drc_script, gds_f]
        if is_main:
            cmd.append(drc_rep)
        run_cmd(cmd, root, timeout=120)

    # 5. Structural Schematic-vs-Layout LVS Check
    lvs_script = os.path.join("layout", "scripts", "verify_lvs.py")
    lvs_rep = os.path.join("layout", "reports", "lvs_report.txt")
    if not os.path.exists(lvs_script):
        lvs_script = os.path.join("scripts", "verify_lvs.py")
        lvs_rep = os.path.join("reports", "lvs_report.txt")
    if os.path.exists(lvs_script):
        run_cmd([sys.executable, lvs_script, root, "", lvs_rep], root, timeout=60)

    print("\n[FULL FLOW PASS] Schematics, RTL Simulation, Synthesis Audit, DRC, and LVS verified cleanly!")


if __name__ == "__main__":
    main()
