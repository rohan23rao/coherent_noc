#!/usr/bin/env python3
"""Synthesis: sv2v -> yosys -> abc against a standard-cell Liberty, then OpenSTA.

Per block and corner, writes out/<top>.<pdk>.<corner>/summary.json with:

  * cell count and area in um^2, from `stat -liberty`
  * flop count, counted before technology mapping
  * minimum period and critical path from OpenSTA (sta.tcl), if `sta` is on PATH

Timing is pre-layout: no wire capacitance and an ideal clock. High-fanout
nets are buffered before timing (fanout_buffer.py).

Clock gating. rtl/lib/clk_gate.sv is replaced by the library's integrated
clock gate (cells/clk_gate.<pdk>.v). With --clockgate N, yosys's `clockgate`
pass also turns every group of N or more flops that share an enable into
enable-less flops behind one gate. Gates are then copied until none drives
more than --max-clock-loads clock pins (clock_gates.py).

Usage:
  oss_synth.py --top router --pdk asap7 --corner tt --period 500
  oss_synth.py --top l1_cache --pdk sky130 --corner tt --period 10000
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

import clock_gates
import fanout_buffer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
# SYN_OUT moves the outputs, for runs that are compared with each other
OUT_ROOT = os.environ.get("SYN_OUT") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "out")
WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".work")

# The yosys binary. Results from two yosys versions are not comparable, so the
# version is written into every summary.
YOSYS = os.environ.get("YOSYS", "yosys")


def yosys_version():
    r = subprocess.run([YOSYS, "-V"], capture_output=True, text=True)
    m = re.search(r"Yosys (\S+)", r.stdout)
    return m.group(1) if m else None


# Elaboration parameters per top. Only values that differ from the module
# default are listed: passing a default again through `-chparam` makes yosys
# 0.33 derive a parameterised copy of a module that is also instantiated
# elsewhere in the file, and it then fails an internal assertion.
#
# The defaults MY_X/MY_Y = 0, TILE_ID = 0 and BANK_ID = 0 are the corner
# instance. dir_ctrl's ENABLE_E defaults to 0 (MSI); the system uses 1 (MESI).
TOP_PARAMS = {
    "dir_ctrl": {"ENABLE_E": 1},
}

# Modules replaced by an empty stub and marked as black boxes. A behavioural
# array would otherwise map to flip-flops.
BLACKBOX = ("sram_1rw", "mem_model")

# Per PDK: Liberty path, the cell that drives the inputs in STA, the buffer
# for high-fanout nets, the default abc delay targets in ps (one unreachable,
# one relaxed), and the assumed array timing in ps (clock-to-output, setup):
# about 12 and 3 FO4, since no memory compiler is available for either.
PDKS = {
    "asap7": {
        "lib": "/opt/pdk/asap7/merged/asap7_rvt_{corner}.lib",
        "driver": "INVx2_ASAP7_75t_R",
        "buffer": "BUFx4_ASAP7_75t_R",
        "sram_ps": (200, 50),
        # clock gate: cell, enable, clock, gated clock, test enable
        "icg": ("ICGx4_ASAP7_75t_R", "ENA", "CLK", "GCLK", "SE"),
        "targets": (250.0, 1000.0),
        "corners": {"tt": "0.70 V, 25 C", "ss": "0.63 V, 100 C"},
    },
    "sky130": {
        "lib": "/opt/pdk/sky130/merged/sky130_fd_sc_hd__{corner}_*.lib",
        "driver": "sky130_fd_sc_hd__inv_2",
        "buffer": "sky130_fd_sc_hd__buf_4",
        "sram_ps": (1200, 300),
        "icg": ("sky130_fd_sc_hd__sdlclkp_4", "GATE", "CLK", "GCLK", "SCE"),
        "targets": (2500.0, 8000.0),
        "corners": {"tt": "1.80 V, 25 C"},
    },
}


def run(cmd, log=None, **kw):
    if log:
        with open(log, "w") as f:
            return subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, **kw)
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def rtl_sources(sram, pdk):
    """The file list, from sim/Makefile, with the black boxes and the clock
    gate cell substituted."""
    r = run(["make", "-C", os.path.join(ROOT, "sim"), "print-rtl-srcs"])
    files = [l.strip() for l in r.stdout.splitlines() if l.strip().startswith("/")]
    if not files:
        raise SystemExit("could not read the file list from sim/Makefile")
    out = []
    for f in files:
        base = os.path.basename(f)
        if base == "mem_model.sv" or (base == "sram_1rw.sv" and sram == "blackbox"):
            out.append(os.path.join(ROOT, "syn", "blackbox", base))
        elif base == "clk_gate.sv":
            out.append(os.path.join(ROOT, "syn", "cells", f"clk_gate.{pdk}.v"))
        else:
            out.append(f)
    return out


def sv2v_convert(files):
    """SystemVerilog -> Verilog-2005 with sv2v, cached on a hash of the inputs.

    yosys's own front end does not handle packages, packed structs or typed
    enums.
    """
    os.makedirs(WORK, exist_ok=True)
    h = hashlib.sha256()
    for f in files:
        h.update(f.encode())
        h.update(open(f, "rb").read())
    key = h.hexdigest()[:16]
    dst = os.path.join(WORK, f"design_{key}.v")
    if not os.path.exists(dst):
        sv2v = shutil.which("sv2v")
        if not sv2v:
            raise SystemExit(
                "sv2v is not on PATH. Releases: github.com/zachjs/sv2v")
        r = run([sv2v, "-DSYNTHESIS", f"--write={dst}"] + files)
        if r.returncode != 0:
            sys.stderr.write(r.stdout + r.stderr)
            raise SystemExit("sv2v failed")
    return dst


def yosys_script(design, top, lib, period_ps, outdir, max_fanout=16,
                 flatten=True, abc_effort="high", icg=None, clockgate=0):
    # passed to `hierarchy -chparam`; yosys derives a $paramod copy of the top,
    # which is renamed back after synth (see the script below)
    params = "".join(f" -chparam {k} {v}"
                     for k, v in TOP_PARAMS.get(top, {}).items())
    bb = " ".join(BLACKBOX)
    flatten = " -flatten" if flatten else ""
    # `&dch -f` improves the result but needs a lot of memory on wide
    # combinational blocks (14 GB on mshr_file, a 362,643-gate network into
    # abc). "low" drops it.
    dch = "&get,-n;&dch,-f;" if abc_effort == "high" else "&get,-n;"
    # Flops with an enable are still generic cells with an enable pin after
    # `synth`. dfflibmap would turn each enable into a mux in front of the
    # flop; clockgate first moves the enable of every large enough group onto
    # a clock gate.
    cg = ""
    if clockgate:
        cell, en, clk, gclk, test = icg
        cg = (f"clockgate -pos {cell} {en}:{clk}:{gclk} -tie_lo {test} "
              f"-min_net_size {clockgate}\n")
    return f"""
# the library cells as black boxes, so the netlist can instantiate a clock gate
read_liberty -lib {lib}
read_verilog {design}
setattr -mod -set blackbox 1 {bb}
hierarchy -check -top {top}{params}
proc; opt_expr; opt_clean
check -assert
synth{flatten}
{cg}# generic flop count, before the library renames them
tee -o {outdir}/stat_premap.txt stat -top {top}
# name the flops after the register they implement, so a timing report can
# be read back to the RTL
autoname t:$_DFF*_ t:$_SDFF*_ t:$_DLATCH*_
dfflibmap -liberty {lib}
abc -liberty {lib} -D {period_ps} -script +strash;{dch}&nf,-D,{period_ps};&put;buffer,-N,{max_fanout},-p;upsize,-D,{period_ps};dnsize,-D,{period_ps}
setundef -zero
opt_clean -purge
# no $display/$error may survive into the netlist
select -assert-none t:$print
rename -top {top}
write_verilog -noattr {outdir}/netlist.v
write_blif {outdir}/mapped.blif
stat -liberty {lib}
"""


def blackbox_liberty(netlist, outdir, sram_ps):
    """Rename black-box instances and write a Liberty for them.

    Returns the Liberty path, or None if the netlist has no black boxes
    (router and tile_nic have no arrays).
    """
    import subprocess as sp
    lib = os.path.join(outdir, "blackboxes.lib")
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "blackbox_lib.py")
    r = sp.run([sys.executable, script, netlist, lib,
                str(sram_ps[0]), str(sram_ps[1])],
               capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout + r.stderr)
        raise SystemExit("blackbox_lib.py failed")
    return lib if os.path.exists(lib) else None


def opensta(top, lib, netlist, period_ns, outdir, driver=None, bb_lib=None):
    """Static timing with OpenSTA (sta.tcl). Returns None if `sta` is not on PATH."""
    sta = shutil.which("sta")
    if not sta:
        return None
    env = dict(os.environ,
               STA_LIB=lib, STA_NETLIST=netlist, STA_TOP=top,
               STA_PERIOD_NS=str(period_ns), STA_OUT=outdir)
    if bb_lib:
        env["STA_BB_LIB"] = bb_lib
    if driver:
        env["STA_DRIVER"] = driver
    tcl = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sta.tcl")
    r = run([sta, "-no_init", "-no_splash", "-exit", tcl], env=env)
    txt = r.stdout + r.stderr
    open(os.path.join(outdir, "sta.rpt"), "w").write(txt)

    # A Liberty can load cleanly and still lack timing tables for most cells
    # (see merge_lib.py). OpenSTA only warns, and every target period then
    # closes with zero slack. Treated as an error.
    blind = len(re.findall(r"no table models found", txt))
    notmpl = len(re.findall(r"table template \S+ not found", txt))
    if blind or notmpl:
        raise SystemExit(
            f"{os.path.basename(lib)} is missing timing data: {blind} timing "
            f"groups with no table model, {notmpl} references to undeclared "
            f"templates. Re-merge the Liberty with merge_lib.py.")
    m = re.search(r"^STA_MIN_PERIOD_NS\s+([0-9.]+)", txt, re.M)
    min_period = float(m.group(1)) if m else None

    # worst clock gate enable at that period: slack, and where it starts
    gate_enable = None
    if "==== clock gate enables ====" in txt:
        g = txt.split("==== clock gate enables ====", 1)[1]
        g = g.split("==== summary ====", 1)[0]
        sl = re.search(r"^\s*(-?[0-9.]+)\s+slack", g, re.M)
        st = re.search(r"Startpoint: (\S+)", g)
        if sl:
            gate_enable = {"slack_ns": float(sl.group(1)),
                           "start": st.group(1) if st else None}

    # Worst single stage on the critical path and its fanout, to tell a path
    # limited by one heavily loaded net from one limited by logic depth.
    worst_stage = worst_fanout = None
    body = txt.split("==== report_checks -path_delay min", 1)[0]
    body = body.split("==== report_checks -path_delay max", 1)[-1]
    # the first path in the report is the one that sets the period
    first = body.split("slack (", 1)[0]
    sp = re.search(r"Startpoint: (\S+)", first)
    ep = re.search(r"Endpoint: (\S+)", first)
    path = {
        "start": sp.group(1) if sp else None,
        "end": ep.group(1) if ep else None,
        "levels": len(re.findall(r"/\w+ \(\w+\)\s*$", first, re.M)) // 1,
    }
    body = first
    for fan, _cap, _slew, delay in re.findall(
            r"^\s*(\d+)\s+([0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s+[0-9.]+\s+[v^]\s",
            body, re.M):
        d = float(delay)
        if worst_stage is None or d > worst_stage:
            worst_stage, worst_fanout = d, int(fan)
    path["clock_gate_enable"] = gate_enable
    return min_period, worst_stage, worst_fanout, path


def parse_stat(log):
    area = cells = flops = None
    for line in log.splitlines():
        m = re.search(r"Chip area for (?:top )?module '\\?\S+': ([0-9.]+)", line)
        if m:
            area = float(m.group(1))
        # yosys 0.33 prints "Number of cells: N", later versions "N <area> cells"
        m = (re.search(r"Number of cells:\s+(\d+)", line)
             or re.match(r"\s+(\d+)\s+\S+\s+cells$", line))
        if m:
            cells = int(m.group(1))
    return area, cells


def parse_flops(premap):
    """Generic sequential cells, counted before technology mapping."""
    if not os.path.exists(premap):
        return None
    txt = open(premap, errors="replace").read()
    kinds = r"\$_(?:S?DFF|DFFSR|DLATCH|SR)\S*"
    # name then count in yosys 0.33, count then name later
    return (sum(int(n) for n in re.findall(
                r"^\s+%s\s+(\d+)" % kinds, txt, re.M))
            + sum(int(n) for n in re.findall(
                r"^\s+(\d+)\s+%s\s*$" % kinds, txt, re.M)))


def one_run(args, lib, design, period_ps):
    """One synth + STA at one target period. Returns the summary dict."""
    outdir = os.path.join(OUT_ROOT, f"{args.top}.{args.pdk}.{args.corner}")
    os.makedirs(outdir, exist_ok=True)
    ys = os.path.join(outdir, "synth.ys")
    with open(ys, "w") as f:
        f.write(yosys_script(design, args.top, lib, period_ps, outdir,
                             args.max_fanout, args.flatten,
                             args.abc_effort, PDKS[args.pdk]["icg"],
                             args.clockgate))
    t0 = time.time()
    log = os.path.join(outdir, "yosys.log")
    r = run([YOSYS, "-q", "-l", log, ys])
    wall = time.time() - t0
    text = open(log, errors="replace").read()

    # Negative return code = killed by a signal, nearly always the OOM killer
    # in abc. Retry once without &dch; the summary records abc_effort.
    if r.returncode < 0 and args.abc_effort == "high":
        sys.stderr.write(f"  {args.top}: yosys killed (signal "
                         f"{-r.returncode}); retrying with --abc-effort low\n")
        args.abc_effort = "low"
        with open(ys, "w") as f:
            f.write(yosys_script(design, args.top, lib, period_ps, outdir,
                                 args.max_fanout, args.flatten, "low",
                                 PDKS[args.pdk]["icg"], args.clockgate))
        t0 = time.time()
        r = run([YOSYS, "-q", "-l", log, ys])
        wall = time.time() - t0
        text = open(log, errors="replace").read()

    if r.returncode != 0 or "ERROR" in text:
        sys.stderr.write("\n".join(
            l for l in text.splitlines() if "ERROR" in l) + "\n")
        raise SystemExit(f"yosys failed for {args.top} -- see {log}")

    area, cells = parse_stat(text)
    flops = parse_flops(os.path.join(outdir, "stat_premap.txt"))
    period_ns = period_ps / 1000.0
    netlist = os.path.join(outdir, "netlist.v")
    bb_lib = blackbox_liberty(netlist, outdir, PDKS[args.pdk]["sram_ps"])
    # copy over-loaded clock gates first: the copies load the enable nets
    ncg, cg_area = clock_gates.clone(netlist, lib, args.max_clock_loads)
    # abc leaves nets driven by registers and ports unbuffered
    nbuf, buf_area = fanout_buffer.main(netlist, lib, PDKS[args.pdk]["buffer"],
                                        args.max_fanout)
    cells = (cells or 0) + nbuf + ncg
    area = (area or 0.0) + buf_area + cg_area
    gates = clock_gates.stats(netlist, lib)
    sta_res = opensta(args.top, lib, netlist, period_ns, outdir, args.driver,
                      bb_lib)
    achieved, worst_stage, worst_fanout, path = (
        sta_res if sta_res else (None, None, None, None))
    return {
        "top": args.top, "pdk": args.pdk, "corner": args.corner,
        "target_ps": period_ps, "sram": args.sram,
        "flattened": args.flatten,
        "abc_effort": args.abc_effort,
        "cells": cells, "flops": flops, "area_um2": area,
        "fanout_buffers": nbuf,
        "clockgate_min_flops": args.clockgate,
        "max_clock_loads": args.max_clock_loads,
        "clock_gates": gates["clock_gates"],
        "flops_by_gate_depth": gates["flops_by_gate_depth"],
        # registers whose only gate is the module's own, with their flop count
        "root_gate_only": gates["root_gate_only"],
        "sram_clk_to_q_ps": PDKS[args.pdk]["sram_ps"][0],
        "sram_setup_ps": PDKS[args.pdk]["sram_ps"][1],
        "min_period_ns": round(achieved, 4) if achieved else None,
        "critical_path": path,
        "fmax_mhz": (round(1000.0 / achieved, 1)
                     if achieved and achieved > 0 else None),
        "worst_stage_ns": worst_stage,
        "worst_stage_fanout": worst_fanout,
        "yosys_version": yosys_version(),
        "yosys_seconds": round(wall, 1),
        "liberty": os.path.basename(lib),
        "outdir": outdir,
    }


def best_of(args, lib, design):
    """Synthesize at each target period and keep the run with the shortest path.

    abc stops optimising once its target is met, so one run only shows that the
    target was reachable. An unreachable target makes it map for minimum delay;
    a relaxed one gives the smaller netlist. The best run's netlist and timing
    report are kept in <outdir>/best.
    """
    best, tried = None, []
    for t in args.targets:
        res = one_run(args, lib, design, t)
        if res["min_period_ns"] is None:
            raise SystemExit("OpenSTA reported no slack; see sta.rpt in "
                             + res["outdir"])
        tried.append({"target_ps": t, "critical_path_ns": res["min_period_ns"],
                      "cells": res["cells"], "area_um2": res["area_um2"]})
        print(f"    {t:>6.0f} ps target -> {res['min_period_ns']:.4f} ns, "
              f"{res['cells']} cells")
        if best is None or res["min_period_ns"] < best["min_period_ns"]:
            best = res
            keep = os.path.join(res["outdir"], "best")
            os.makedirs(keep, exist_ok=True)
            for f in ("netlist.v", "sta.rpt", "blackboxes.lib"):
                src = os.path.join(res["outdir"], f)
                if os.path.exists(src):
                    shutil.copy2(src, os.path.join(keep, f))
    best["tried"] = tried

    # the same netlist timed at the other corners of this library
    best["corners"] = {args.corner: best["min_period_ns"]}
    keep = os.path.join(best["outdir"], "best")
    for corner in args.also_corner:
        import glob
        hits = sorted(glob.glob(PDKS[args.pdk]["lib"].format(corner=corner)))
        if not hits:
            raise SystemExit(f"no Liberty for {args.pdk}/{corner}")
        cdir = os.path.join(keep, corner)
        os.makedirs(cdir, exist_ok=True)
        bb = os.path.join(keep, "blackboxes.lib")
        period_ns = best["min_period_ns"]
        r = opensta(args.top, hits[0], os.path.join(keep, "netlist.v"), period_ns,
                    cdir, args.driver, bb if os.path.exists(bb) else None)
        if r and r[0] is not None:
            best["corners"][corner] = round(r[0], 4)
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", required=True)
    ap.add_argument("--pdk", required=True, choices=("asap7", "sky130"))
    ap.add_argument("--corner", default="tt")
    ap.add_argument("--targets", default=None,
                    help="comma-separated abc delay targets in ps; the run "
                         "with the shortest critical path is reported")
    ap.add_argument("--also-corner", default="", dest="also_corner",
                    help="comma-separated extra corners to time the best "
                         "netlist at, e.g. ss")
    ap.add_argument("--period", type=float, default=500.0,
                    help="abc delay target, in PICOSECONDS for every PDK -- "
                         "abc normalises the Liberty's own time unit")
    ap.add_argument("--abc-effort", choices=("high", "low"), default="high",
                    dest="abc_effort",
                    help="high runs abc's &dch -f, which is where the memory "
                         "goes on wide combinational blocks. The flow retries "
                         "at low automatically if yosys is killed.")
    ap.add_argument("--no-flatten", action="store_false", dest="flatten",
                    default=True,
                    help="keep the hierarchy. Costs roughly 3x in critical "
                         "path because abc cannot optimise across a module "
                         "boundary; needed for blocks that will not fit in "
                         "memory flattened")
    ap.add_argument("--max-fanout", type=int, default=16,
                    dest="max_fanout",
                    help="fanout cap for abc's buffer pass")
    ap.add_argument("--clockgate", type=int, default=0, metavar="N",
                    help="gate the clock of every group of N or more flops "
                         "that share an enable; 0 leaves the enables as muxes")
    ap.add_argument("--max-clock-loads", type=int, default=32,
                    dest="max_clock_loads",
                    help="clock pins one clock gate may drive before it is "
                         "copied")
    ap.add_argument("--driver", default=None,
                    help="library cell for set_driving_cell in STA")
    ap.add_argument("--sram", default="blackbox",
                    choices=("blackbox", "flops"))
    ap.add_argument("--lib", default=None, help="override the merged Liberty")
    ap.add_argument("--design", default=None,
                    help="a pre-converted Verilog-2005 file, skipping sv2v. "
                         "The black-box substitution is then the caller's "
                         "business, so --sram is ignored.")
    args = ap.parse_args()
    args.also_corner = [c for c in args.also_corner.split(",") if c]

    pdk = PDKS[args.pdk]
    lib = args.lib or os.environ.get(f"{args.pdk.upper()}_LIB")
    if not lib:
        import glob
        hits = sorted(glob.glob(pdk["lib"].format(corner=args.corner)))
        if not hits:
            raise SystemExit(
                f"No Liberty for {args.pdk}/{args.corner}.\n"
                f"Looked for: {pdk['lib'].format(corner=args.corner)}\n"
                f"Run `make -C syn pdk-{args.pdk}` to fetch and build "
                f"it, or set {args.pdk.upper()}_LIB.")
        lib = hits[0]
    if not os.path.exists(lib):
        raise SystemExit(f"Liberty not found: {lib}")
    if args.driver is None:
        args.driver = pdk["driver"]
    if args.targets == "default":
        args.targets = list(pdk["targets"])
    elif args.targets:
        args.targets = [float(t) for t in args.targets.split(",")]

    design = args.design or sv2v_convert(rtl_sources(args.sram, args.pdk))

    res = (best_of(args, lib, design) if args.targets
           else one_run(args, lib, design, args.period))

    # the summary is copied into results/, so keep machine paths out of it
    summary = dict(res, outdir=os.path.relpath(res["outdir"], ROOT))
    with open(os.path.join(res["outdir"], "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)

    fmax = res["fmax_mhz"]
    print(f"{args.top:11s} {args.pdk}/{args.corner}  "
          f"cells {res['cells']:>7}  flops {res['flops']:>6}  "
          f"area {res['area_um2']:>11.1f} um2  "
          f"period {res['min_period_ns'] or float('nan'):>7.3f} ns  "
          f"fmax {fmax if fmax else float('nan'):>7.1f} MHz  "
          f"worst stage {res['worst_stage_ns'] or float('nan'):.3f} ns "
          f"@ fanout {res['worst_stage_fanout']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
