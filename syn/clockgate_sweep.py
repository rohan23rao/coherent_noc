#!/usr/bin/env python3
"""Synthesize the blocks at several clock gating thresholds and compare.

    YOSYS=... syn/clockgate_sweep.py --pdk asap7 --sizes 0,2,8,32

Each threshold N is one run of oss_synth.py --clockgate N into its own output
directory, syn/out/cg<N>, followed by power.py on two workloads there. N = 0
is the module-level gate alone: yosys leaves every enable as a mux.

Writes syn/out/clockgate_sweep.<pdk>.json: per threshold and block, the
cells, flops, clock gates, period, how many flops sit behind how many gates,
the share of clock edges that still reach a flop, and the power.
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BLOCKS = ("tile_nic", "router", "dir_ctrl", "l1_cache")
WORKLOADS = ("all_idle", "busy_shared")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdk", default="asap7")
    ap.add_argument("--sizes", default="0,2,8,32")
    ap.add_argument("--blocks", nargs="*", default=list(BLOCKS))
    args = ap.parse_args()
    out = {}
    for n in (int(x) for x in args.sizes.split(",")):
        root = os.path.join(HERE, "out", f"cg{n}")
        env = dict(os.environ, SYN_OUT=root)
        for top in args.blocks:
            subprocess.run([sys.executable, os.path.join(HERE, "oss_synth.py"),
                            "--top", top, "--pdk", args.pdk, "--corner", "tt",
                            "--targets", "default", "--clockgate", str(n)],
                           env=env, check=True, stdout=subprocess.DEVNULL)
        subprocess.run([sys.executable, os.path.join(HERE, "power.py"),
                        "--pdk", args.pdk, "--corners", "tt",
                        "--workloads", *WORKLOADS, "--blocks", *args.blocks],
                       env=env, check=True)
        out[str(n)] = {}
        for top in args.blocks:
            s = json.load(open(os.path.join(
                root, f"{top}.{args.pdk}.tt", "summary.json")))
            p = json.load(open(os.path.join(
                root, "power", f"{top}.{args.pdk}.json")))["corners"]["tt"]
            out[str(n)][top] = {
                "cells": s["cells"], "flops": s["flops"],
                "clock_gates": s["clock_gates"],
                "flops_by_gate_depth": s["flops_by_gate_depth"],
                "min_period_ns": s["min_period_ns"],
                "clock_gate_enable": s["critical_path"].get("clock_gate_enable"),
                "replay_period_ps": 1000,
                "power_w": {w: p[w]["total_w"] for w in WORKLOADS},
                "leakage_w": {w: p[w]["total"]["leakage"] for w in WORKLOADS},
                "clock_edges_delivered": {
                    w: p[w]["clock_gating"]["clock_edges_delivered"]
                    for w in WORKLOADS},
            }
        dst = os.path.join(HERE, "out", f"clockgate_sweep.{args.pdk}.json")
        with open(dst, "w") as f:
            json.dump(out, f, indent=1, sort_keys=True)
            f.write("\n")
        print("wrote", dst, flush=True)


if __name__ == "__main__":
    main()
