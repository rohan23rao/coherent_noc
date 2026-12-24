#!/usr/bin/env python3
"""Cells and delay of the L1 clamp module, l1_iso.

The module has no clock, so the period search of oss_synth.py does not apply
to it. This maps it with yosys and abc and asks OpenSTA for the longest path
from a data input to its output, with the same driving cell and output load
as the other blocks. That delay is what the clamps add to every output of
the L1. The clamp enable is not timed: it only moves while the L1 clock is
stopped.

    YOSYS=... syn/clamp_delay.py --pdk asap7 [--corners tt,ss]

Writes $SYN_OUT/l1_iso.<pdk>.json, and the netlist where power.py looks for
it.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import oss_synth  # noqa: E402

OUT = os.environ.get("SYN_OUT") or os.path.join(HERE, "out")
LOAD_PF = 0.001          # the output load sta.tcl uses


def lib_of(pdk, corner):
    paths = glob.glob(oss_synth.PDKS[pdk]["lib"].format(corner=corner))
    if not paths:
        raise SystemExit(f"no Liberty for {pdk} {corner}")
    return paths[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdk", default="asap7")
    ap.add_argument("--corners", default="tt")
    a = ap.parse_args()
    corners = a.corners.split(",")
    # the directory layout of oss_synth.py, so power.py finds the netlist
    work = os.path.join(OUT, f"l1_iso.{a.pdk}.{corners[0]}", "best")
    os.makedirs(work, exist_ok=True)

    v = oss_synth.sv2v_convert(oss_synth.rtl_sources("blackbox", a.pdk))
    netlist = os.path.join(work, "netlist.v")
    lib = lib_of(a.pdk, corners[0])
    script = (f"read_verilog -defer {v}; hierarchy -top l1_iso; "
              f"synth -top l1_iso -flatten; abc -liberty {lib}; opt_clean; "
              f"tee -o {work}/stat.txt stat -liberty {lib}; "
              f"write_verilog -noattr {netlist}")
    r = subprocess.run([oss_synth.YOSYS, "-q", "-p", script],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("yosys failed:\n" + (r.stdout + r.stderr)[-2000:])
    stat = open(f"{work}/stat.txt").read()
    cells = int(re.search(r"^\s*(\d+)\s+\S+\s+cells$", stat, re.M).group(1))
    kinds = dict((m.group(3), int(m.group(1))) for m in re.finditer(
        r"^\s*(\d+)\s+(\S+)\s+(\w+)$", stat, re.M)
        if m.group(3) not in ("cells", "wires", "ports"))

    res = {"top": "l1_iso", "pdk": a.pdk, "cells": cells, "cell_types": kinds,
           "yosys_version": oss_synth.yosys_version(), "delay_ns": {}}
    for c in corners:
        tcl = os.path.join(work, f"delay.{c}.tcl")
        with open(tcl, "w") as f:
            f.write(f"""read_liberty {lib_of(a.pdk, c)}
read_verilog {netlist}
link_design l1_iso
set_cmd_units -time ns -capacitance pf -resistance kohm -voltage v
create_clock -name vclk -period 10
set ins {{}}
foreach p [all_inputs] {{ if {{[get_full_name $p] ne "iso_i"}} {{ lappend ins $p }} }}
set_driving_cell -lib_cell {oss_synth.PDKS[a.pdk]["driver"]} $ins
set_load {LOAD_PF} [all_outputs]
set_input_delay 0 -clock vclk $ins
set_output_delay 0 -clock vclk [all_outputs]
set_false_path -from [get_ports iso_i]
report_checks -path_delay max -digits 4 -format full
""")
        r = subprocess.run(["sta", "-no_init", "-exit", tcl],
                           capture_output=True, text=True)
        rpt = r.stdout + r.stderr
        open(os.path.join(work, f"delay.{c}.rpt"), "w").write(rpt)
        m = re.search(r"^\s*(-?[\d.]+)\s+data arrival time", rpt, re.M)
        if not m:
            raise SystemExit("no path in the OpenSTA report:\n" + rpt[-1500:])
        res["delay_ns"][c] = float(m.group(1))
    dst = os.path.join(OUT, f"l1_iso.{a.pdk}.json")
    with open(dst, "w") as f:
        json.dump(res, f, indent=1, sort_keys=True)
        f.write("\n")
    print(f"l1_iso {a.pdk}: {cells} cells {kinds}, input to output "
          + ", ".join(f"{c} {d * 1e3:.1f} ps" for c, d in res["delay_ns"].items()))


if __name__ == "__main__":
    main()
