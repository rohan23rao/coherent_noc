#!/usr/bin/env python3
"""Power of one tile from simulated activity.

For each block (L1, directory bank, network interface, router) and each
workload recorded by tb/tests/bench_power.py:

  1. replay the block's port trace into its mapped netlist (replay.py) and
     stop if any output differs from the RTL on any cycle
  2. read the SAIF from that replay into OpenSTA and report power (power.tcl)

Writes out/power/<top>.<pdk>.json: per corner and workload, OpenSTA's power
groups at the replay period, the clock net added by hand, the share of pins
with simulated activity and the number of cycles compared. The netlists are
the ones oss_synth.py left in out/<top>.<pdk>.<corner>/best.

What the numbers leave out: no clock tree (ideal clock, so only the pin
capacitance on the clock net), no glitches (zero-delay simulation), no wire
capacitance, no array power (black boxes).

Usage:
  power.py [--pdk asap7] [--corners tt,ss] [--blocks l1_cache ...]
           [--workloads busy_private ...]
           [--window WORKLOAD:FROM_MARK:TO_MARK ...]
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys

import clock_gates
import replay

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
OUT = os.environ.get("SYN_OUT") or os.path.join(HERE, "out")
TRACES = os.environ.get("POWER_TRACE_DIR", os.path.join(ROOT, "sim", "power"))
BLOCKS = ("l1_cache", "dir_ctrl", "tile_nic", "router")
# The replay runs at this period and OpenSTA reports power at it. The activity
# per cycle does not depend on the period in a zero-delay simulation, so the
# report scales the dynamic part to whatever period it quotes.
REPLAY_PERIOD_PS = 1000

# Below this share of annotated pins the result is not used. Counted over the
# pins that have a net.
MIN_ANNOTATED = 0.95

LIBS = {
    "asap7": "/opt/pdk/asap7/merged/asap7_rvt_{corner}.lib",
    "sky130": "/opt/pdk/sky130/merged/sky130_fd_sc_hd__{corner}_*.lib",
}

SRAM_WRAP = """
module sram_1rw_D{d}_W{w} (clk, en_i, we_i, addr_i, wdata_i, wmask_i, rdata_o);
  input clk, en_i, we_i;
  input [{a}-1:0] addr_i;
  input [{w}-1:0] wdata_i;
  input [{w}/8-1:0] wmask_i;
  output [{w}-1:0] rdata_o;
  sram_1rw #(.WIDTH({w}), .DEPTH({d})) u_model (
    .clk (clk), .en_i (en_i), .we_i (we_i), .addr_i (addr_i),
    .wdata_i (wdata_i), .wmask_i (wmask_i), .rdata_o (rdata_o));
endmodule
"""


def array_models(netlist, bdir):
    """Behavioural models for the array black boxes a netlist instantiates."""
    text = open(netlist).read()
    confs = sorted(set(re.findall(r"\bsram_1rw_D(\d+)_W(\d+)\b", text)))
    if not confs:
        return []
    os.makedirs(bdir, exist_ok=True)
    path = os.path.join(bdir, "arrays.v")
    with open(path, "w") as f:
        for d, w in confs:
            a = max(1, (int(d) - 1).bit_length())
            f.write(SRAM_WRAP.format(d=d, w=w, a=a))
    return [path, os.path.join(ROOT, "rtl", "lib", "sram_1rw.sv")]


def sta_power(lib, netlist, top, period_ps, saif, bb_lib, log, clock_runs=1.0):
    """clock_runs is the share of cycles in which the block's clock had a
    pulse. OpenSTA takes the activity of the clock port and of the pins on
    its net from the clock's period, not from the SAIF, so a clock that is
    stopped from outside the block is given a period that much longer. All
    other activity is absolute toggle rates from the SAIF and does not
    depend on the period."""
    env = dict(os.environ, PWR_LIB=lib, PWR_NETLIST=netlist, PWR_TOP=top,
               PWR_PERIOD_NS=str(period_ps / 1000.0 / max(clock_runs, 1e-6)),
               PWR_SAIF=saif)
    if bb_lib and os.path.exists(bb_lib):
        env["PWR_BB_LIB"] = bb_lib
    r = subprocess.run(["sta", "-no_init", "-no_splash", "-exit",
                        os.path.join(HERE, "power.tcl")],
                       env=env, capture_output=True, text=True)
    txt = r.stdout + r.stderr
    open(log, "w").write(txt)
    ann = re.search(r"^saif\s+(\d+)\s*\n\s*unannotated\s+(\d+)", txt, re.M)
    if not ann:
        raise SystemExit(f"no activity annotation in {log}")
    a, u = int(ann.group(1)), int(ann.group(2))
    # A pin tied to a constant has no net and so no entry in the SAIF. Its
    # activity is zero either way.
    tied = tied_pins(netlist)
    res = {"pins": a + u, "pins_annotated": a, "pins_tied": tied,
           "annotated": round(a / (a + u), 4),
           "annotated_of_untied": round(a / (a + max(0, u - tied)), 4)}
    for group in ("Sequential", "Combinational", "Clock", "Macro", "Total"):
        m = re.search(r"^%s\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)" % group, txt, re.M)
        if not m:
            raise SystemExit(f"no {group} row in {log}")
        res[group.lower()] = dict(zip(
            ("internal", "switching", "leakage", "total"),
            (float(x) for x in m.groups())))
    # the clock net itself: every pin on it swings once up and once down a
    # cycle, C * V^2 * f. Upper end of the pin capacitance range.
    m = re.search(r"^==== clock net ====.*?Pin capacitance: ([0-9.eE+-]+?)-([0-9.eE+-]+)\s*$.*?"
                  r"Number of loads: (\d+)", txt, re.M | re.S)
    v = lib_voltage(lib)
    if m:
        cap_pf, loads = float(m.group(2)), int(m.group(3))
    elif "no clock port" in txt:
        cap_pf, loads = 0.0, 0
    else:
        raise SystemExit(f"no clock net report in {log}")
    res["clock_net"] = {
        "pin_cap_pf": cap_pf, "loads": loads, "voltage": v,
        "power": clock_runs * cap_pf * 1e-12 * v * v / (period_ps * 1e-12)}
    res["total_w"] = res["total"]["total"] + res["clock_net"]["power"]
    return res


_tied = {}


def tied_pins(netlist):
    if netlist not in _tied:
        _tied[netlist] = len(re.findall(r"\.\w+\(1'h[01]\)", open(netlist).read()))
    return _tied[netlist]


def lib_voltage(lib):
    with open(lib, errors="replace") as f:
        for line in f:
            m = re.match(r"\s*nom_voltage\s*:\s*([0-9.]+)", line)
            if m:
                return float(m.group(1))
    raise SystemExit(f"no nom_voltage in {lib}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdk", default="asap7")
    ap.add_argument("--corners", default="tt",
                    help="comma-separated; the netlist is the first corner's")
    ap.add_argument("--workloads", nargs="*")
    ap.add_argument("--blocks", nargs="*", default=list(BLOCKS))
    ap.add_argument("--window", nargs="*", default=[],
                    help="WORKLOAD:FROM:TO, marks from the workload's meta.json")
    ap.add_argument("--windows-only", action="store_true",
                    help="skip the whole workloads, do the windows")
    args = ap.parse_args()
    corners = args.corners.split(",")

    libs = {}
    for c in corners:
        hits = sorted(glob.glob(LIBS[args.pdk].format(corner=c)))
        if not hits:
            raise SystemExit(f"no Liberty for {args.pdk}/{c}")
        libs[c] = hits[0]
    workloads = args.workloads or sorted(
        d for d in os.listdir(TRACES)
        if os.path.exists(os.path.join(TRACES, d, "meta.json")))
    # (name, workload, first cycle, last cycle)
    runs = [] if args.windows_only else [(w, w, None, None) for w in workloads]
    for spec in args.window:
        w, a, b = spec.split(":")
        marks = json.load(open(os.path.join(TRACES, w, "meta.json")))["marks"]
        runs.append((f"{w}:{a}:{b}", w, marks[a], marks[b]))

    os.makedirs(os.path.join(OUT, "power"), exist_ok=True)
    for top in args.blocks:
        ndir = os.path.join(OUT, f"{top}.{args.pdk}.{corners[0]}")
        netlist = os.path.join(ndir, "best", "netlist.v")
        if not os.path.exists(netlist):
            raise SystemExit(f"{netlist} missing: run oss_synth.py first")
        bdir = os.path.join(ndir, "replay")
        os.makedirs(bdir, exist_ok=True)
        bb_lib = os.path.join(ndir, "best", "blackboxes.lib")
        netlist = replay.plain_names(netlist,
                                     os.path.join(bdir, "netlist.plain.v"))
        any_trace = os.path.join(TRACES, runs[0][1], f"{top}.trace")
        exe = replay.build(netlist, any_trace, libs[corners[0]], bdir,
                           REPLAY_PERIOD_PS, array_models(netlist, bdir))
        stopped_from_outside = replay.clock_enable(any_trace) is not None
        dst = os.path.join(OUT, "power", f"{top}.{args.pdk}.json")
        result = (json.load(open(dst)) if os.path.exists(dst) else
                  {"top": top, "pdk": args.pdk, "replay_period_ps":
                   REPLAY_PERIOD_PS, "corners": {}})
        # (workload, last cycle) -> activity of cycles 0 to there. A window
        # is the difference of two of these; see replay.saif_difference.
        dumps = {}

        def dump_to(w, end):
            if (w, end) not in dumps:
                path = os.path.join(bdir, f"{w}.to_{end}.saif")
                cycles, errs = replay.replay(
                    exe, os.path.join(TRACES, w, f"{top}.trace"), path, None,
                    end, os.path.join(bdir, f"{w}.to_{end}.run.log"))
                if errs:
                    raise SystemExit(f"{top}, {w}: netlist and RTL differ on "
                                     f"{errs} of the first {cycles} cycles")
                dumps[(w, end)] = (path, cycles)
            return dumps[(w, end)]

        for name, w, c0, c1 in runs:
            meta = json.load(open(os.path.join(TRACES, w, "meta.json")))
            tag = name.replace(":", "_")
            saif = os.path.join(bdir, f"{tag}.saif")
            if c0 is None:
                cycles, errs = replay.replay(
                    exe, os.path.join(TRACES, w, f"{top}.trace"), saif, None,
                    None, os.path.join(bdir, f"{tag}.run.log"))
                if errs:
                    raise SystemExit(f"{top}, {name}: netlist and RTL differ "
                                     f"on {errs} cycles")
            else:
                later, cycles = dump_to(w, c1)
                if c0 == 0:
                    shutil.copyfile(later, saif)
                else:
                    replay.saif_difference(later, dump_to(w, c0)[0], saif)
            gating = (clock_gates.activity(netlist, libs[corners[0]], saif)
                      if "clk" in replay.netlist_ports(netlist, top) else None)
            n_cycles = (c1 - c0) if c0 is not None else meta["cycles"]
            runs = 1.0
            if gating and stopped_from_outside:
                pulses = (gating["clock_toggles"] + 1) // 2
                runs = min(1.0, pulses / n_cycles)
            for c in corners:
                p = sta_power(libs[c], netlist, top, REPLAY_PERIOD_PS, saif,
                              bb_lib,
                              os.path.join(bdir, f"{tag}.{c}.power.rpt"), runs)
                if p["annotated_of_untied"] < MIN_ANNOTATED:
                    raise SystemExit(
                        f"{top}, {name}: only {p['annotated_of_untied']:.1%} "
                        f"of the pins with a net have simulated activity")
                p["cycles_compared"] = cycles
                p["cycles"] = n_cycles
                if gating:
                    p["clock_gating"] = {k: v for k, v in gating.items()
                                         if k != "clock_toggles"}
                    if stopped_from_outside:
                        p["clock_runs"] = round(runs, 4)
                if c0 is None:
                    p["ops"] = meta["ops"]
                result["corners"].setdefault(c, {})[name] = p
                print(f"{top:9s} {c} {name:28s} {p['total_w'] * 1e3:8.3f} mW "
                      f"at {REPLAY_PERIOD_PS} ps ({p['annotated']:.1%} of pins "
                      f"annotated, {p['annotated_of_untied']:.1%} of those "
                      f"with a net; {cycles} cycles compared)", flush=True)
            os.remove(saif)
            with open(dst, "w") as f:
                json.dump(result, f, indent=1, sort_keys=True)
                f.write("\n")
        for path, _ in dumps.values():
            os.remove(path)
        print("wrote", dst)


if __name__ == "__main__":
    main()
