#!/usr/bin/env python3
"""
Deterministic Verilog-2005 Structural AST Parser.
Extracts modules, parameters, directional ports with bit widths,
instantiated submodules (including generate-for blocks), and traced nets.
"""

import glob
import os
import re

VERILOG_KEYWORDS = {
    "module", "endmodule", "input", "output", "inout", "wire", "reg", "integer",
    "localparam", "parameter", "assign", "always", "initial", "generate", "endgenerate",
    "for", "if", "else", "case", "casex", "casez", "endcase", "begin", "end",
    "function", "endfunction", "task", "endtask", "genvar", "defparam",
    "posedge", "negedge", "or", "and", "not", "nand", "nor", "xor", "xnor", "buf",
}


def strip_comments(text):
    text = re.sub(r"//.*", "", text)
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return text


def eval_param_expr(expr, params):
    s = str(expr).strip()
    if not s:
        return 1
    for k, v in sorted(params.items(), key=lambda kv: -len(kv[0])):
        s = re.sub(rf"\b{re.escape(k)}\b", str(v), s)
    # Only allow safe integer arithmetic
    if re.fullmatch(r"[\d\s+\-*/()<>]+", s):
        try:
            return int(eval(s.replace("/", "//")))
        except Exception:
            pass
    return None


def compute_port_width(width_expr, params):
    if not width_expr:
        return 1
    m = re.match(r"\[\s*(.+?)\s*:\s*(.+?)\s*\]", width_expr.strip())
    if not m:
        return 1
    hi = eval_param_expr(m.group(1), params)
    lo = eval_param_expr(m.group(2), params)
    if hi is not None and lo is not None:
        return abs(hi - lo) + 1
    return 8


def classify_port(name, direction):
    n = name.lower()
    if any(k in n for k in ("clk", "pclk", "aclk", "sclk", "rst", "reset", "preset")):
        return "CLK_RST"
    if any(k in n for k in ("paddr", "psel", "penable", "pwrite", "pwdata", "prdata", "pready", "pslverr",
                            "axi", "aw", "ar", "wdata", "rdata", "bvalid", "rvalid", "tvalid", "tready",
                            "tlast", "tdata", "haddr", "hwrite", "hwdata", "hrdata")):
        return "BUS"
    if any(k in n for k in ("irq", "err", "fault", "busy", "done", "valid", "ready", "status", "alarm", "epoch")):
        return "STATUS_IRQ"
    return "IO_DATA"


def _find_matching_paren(text, open_idx):
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def parse_params_block(param_str):
    params = {}
    for m in re.finditer(r"\bparameter\s+(?:integer\s+|signed\s+|\[[^\]]+\]\s*)?([A-Za-z_]\w*)\s*=\s*([^,)\n]+)", param_str):
        k, v = m.group(1), m.group(2).strip()
        val = eval_param_expr(v.split("'")[0] if "'" not in v else v.split("'")[-1], params)
        if re.fullmatch(r"\d+'[dD](\d+)", v):
            val = int(re.match(r"\d+'[dD](\d+)", v).group(1))
        elif re.fullmatch(r"\d+'[hH]([0-9a-fA-F]+)", v):
            val = int(re.match(r"\d+'[hH]([0-9a-fA-F]+)", v).group(1), 16)
        params[k] = val if val is not None else v
    return params


def parse_ports_block(port_str, params):
    ports = []
    last_dir = "input"
    last_width = ""
    for raw_item in port_str.split(","):
        item = raw_item.strip()
        if not item:
            continue
        dir_m = re.search(r"\b(input|output|inout)\b", item)
        if dir_m:
            last_dir = dir_m.group(1)
            after_dir = item[dir_m.end():].strip()
            after_type = re.sub(r"^\b(wire|reg|logic|signed)\b\s*", "", after_dir)
            after_type = re.sub(r"^\b(signed)\b\s*", "", after_type)
            wm = re.match(r"(\[[^\]]+\])\s*(.+)$", after_type)
            if wm:
                last_width = wm.group(1).strip()
                pname = wm.group(2).strip()
            else:
                last_width = ""
                pname = after_type.strip()
        else:
            pname = item
        pname = pname.split("=")[0].strip()
        # Handle inline array trailing bounds if any
        pname = re.sub(r"\s*\[[^\]]+\]$", "", pname).strip()
        if pname and re.fullmatch(r"[A-Za-z_]\w*", pname):
            bits = compute_port_width(last_width, params)
            ports.append({
                "name": pname,
                "dir": last_dir,
                "width_str": last_width,
                "bits": bits,
                "role": classify_port(pname, last_dir),
            })
    return ports


def parse_instantiations(body, known_modules, params):
    insts = []
    # Check generate for loops count annotation
    gen_counts = {}
    for gm in re.finditer(r"\bfor\s*\(\s*\w+\s*=\s*0\s*;\s*\w+\s*<\s*([^;]+);", body):
        cnt = eval_param_expr(gm.group(1), params)
        gen_counts[gm.start()] = cnt if cnt else gm.group(1).strip()

    # Walk top-level statements inside module body checking module instantiations
    # Pattern: <mod_type> [#(...)] <inst_name> ( ... );
    idx = 0
    n = len(body)
    pattern = re.compile(r"(?m)(?:^|;|begin|end|:)\s*([A-Za-z_]\w*)\s*(?:#\s*(\())?")
    while idx < n:
        m = pattern.search(body, idx)
        if not m:
            break
        mtype = m.group(1)
        if mtype in VERILOG_KEYWORDS or (known_modules and mtype not in known_modules):
            idx = m.end()
            continue
        cur = m.end()
        param_overrides = {}
        if m.group(2) == "(":
            p_end = _find_matching_paren(body, cur - 1)
            if p_end < 0:
                idx = cur
                continue
            p_blob = body[cur:p_end]
            for pm in re.finditer(r"\.([A-Za-z_]\w*)\s*\(([^)]+)\)", p_blob):
                param_overrides[pm.group(1)] = pm.group(2).strip()
            cur = p_end + 1
        im = re.match(r"\s*([A-Za-z_]\w*)\s*\(", body[cur:])
        if not im:
            idx = cur
            continue
        iname = im.group(1)
        open_p = cur + im.end() - 1
        close_p = _find_matching_paren(body, open_p)
        if close_p < 0:
            idx = open_p + 1
            continue
        conn_blob = body[open_p + 1:close_p]
        conns = []
        # Parse .port(expr) respecting nested parens
        cpos = 0
        while cpos < len(conn_blob):
            cm = re.search(r"\.([A-Za-z_]\w*)\s*\(", conn_blob[cpos:])
            if not cm:
                break
            c_open = cpos + cm.end() - 1
            c_close = _find_matching_paren(conn_blob, c_open)
            if c_close < 0:
                break
            expr = " ".join(conn_blob[c_open + 1:c_close].split())
            conns.append((cm.group(1), expr))
            cpos = c_close + 1
        # Check if inside a generate-for loop
        rep = 1
        for gpos, gcnt in gen_counts.items():
            if gpos < m.start() and m.start() - gpos < 1200:
                rep = gcnt
        insts.append({
            "type": mtype,
            "name": iname,
            "params": param_overrides,
            "conns": conns,
            "repeat": rep,
        })
        idx = close_p + 1
    return insts


def parse_rtl_project(project_dir, explicit_top=None):
    rtl_files = sorted(glob.glob(os.path.join(project_dir, "rtl", "**", "*.v"), recursive=True))
    if not rtl_files:
        return None
    raw_modules = {}
    file_locs = {}
    for rf in rtl_files:
        rel = os.path.relpath(rf, project_dir).replace("\\", "/")
        raw = open(rf, "r", encoding="utf-8", errors="replace").read()
        clean = strip_comments(raw)
        file_locs[rel] = len([ln for ln in clean.splitlines() if ln.strip()])
        pos = 0
        while True:
            mm = re.search(r"\bmodule\s+([A-Za-z_]\w*)", clean[pos:])
            if not mm:
                break
            mname = mm.group(1)
            mstart = pos + mm.end()
            # Optional #(params)
            after = clean[mstart:].lstrip()
            off = len(clean[mstart:]) - len(after)
            p_blob = ""
            cur = mstart + off
            if clean[cur:cur + 1] == "#":
                op = clean.find("(", cur)
                cl = _find_matching_paren(clean, op)
                p_blob = clean[op + 1:cl]
                cur = cl + 1
            # Port list (...)
            op2 = clean.find("(", cur)
            semi = clean.find(";", cur)
            port_blob = ""
            if op2 != -1 and (semi == -1 or op2 < semi):
                cl2 = _find_matching_paren(clean, op2)
                port_blob = clean[op2 + 1:cl2]
                header_end = clean.find(";", cl2) + 1
            else:
                header_end = semi + 1
            endm = clean.find("endmodule", header_end)
            body = clean[header_end:endm] if endm != -1 else clean[header_end:]
            params = parse_params_block(p_blob)
            # Also collect body parameter statements
            params.update(parse_params_block(body))
            ports = parse_ports_block(port_blob, params)
            raw_modules[mname] = {
                "name": mname,
                "file": rel,
                "params": params,
                "ports": ports,
                "body": body,
                "loc": len([ln for ln in body.splitlines() if ln.strip()]) + 1,
            }
            pos = (endm + 9) if endm != -1 else len(clean)

    known = set(raw_modules.keys())
    for mname, info in raw_modules.items():
        info["insts"] = parse_instantiations(info["body"], known, info["params"])
        del info["body"]

    # Determine top module
    instantiated = {ins["type"] for m in raw_modules.values() for ins in m["insts"]}
    roots = [m for m in raw_modules if m not in instantiated]
    if explicit_top and explicit_top in raw_modules:
        top = explicit_top
    elif len(roots) == 1:
        top = roots[0]
    elif roots:
        # Pick root with highest instance count or '_top' suffix
        top_named = [r for r in roots if r.endswith("_top") or r == "soc_top"]
        top = top_named[0] if top_named else max(roots, key=lambda r: len(raw_modules[r]["insts"]))
    else:
        top = next(iter(raw_modules))

    return {
        "top": top,
        "modules": raw_modules,
        "rtl_files": sorted(file_locs.keys()),
        "total_loc": sum(file_locs.values()),
    }
