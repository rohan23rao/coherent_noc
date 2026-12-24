#!/usr/bin/env python3
"""Copy one version's measurements from the build directories into results/.

    scripts/collect_results.py v5 [--syn syn/out/v5]
    scripts/collect_results.py v4 --power-baseline

What is copied, when it exists (<syn> is --syn, $SYN_OUT or syn/out):

  sim/bench.json                         -> results/<v>/bench.json
  <syn>/<block>.<pdk>.tt/summary.json    -> results/<v>/synth/<block>.<pdk>.tt.json
  <syn>/power/<block>.<pdk>.json         -> results/<v>/power/<block>.<pdk>.json
  <traces>/<workload>/meta.json          -> results/<v>/power/workloads.json
  sim/gating/gate1/<case>/stats.json     -> results/<v>/gating.json
  sim/power_gating/stats.json            -> results/<v>/sleep.json
  sim/sleep_policy/stats.json            -> results/<v>/policy.json
  syn/out/clockgate_sweep.<pdk>.json     -> results/<v>/clockgate_sweep.<pdk>.json
  <syn>/l1_iso.<pdk>.json                -> results/<v>/clamps.<pdk>.json

The blocks are the four of a tile and, when they have been synthesized, the
power controller and the isolation clamps.

--power-baseline is for v4, whose benchmark and synthesis results are already
in results/v4 from an older yosys. The netlists the power numbers come from
were synthesized again with the yosys that the later versions use, and their
summaries go to results/v4/power/synth so the two sets stay apart.

Nothing here computes anything. scripts/report.py reads results/.
"""
import argparse
import glob
import json
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLOCKS = ("l1_cache", "dir_ctrl", "router", "tile_nic", "pwr_ctrl", "l1_iso",
          "sleep_policy")


def copy(src, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    print("  ", os.path.relpath(dst, ROOT))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("version")
    ap.add_argument("--power-baseline", action="store_true")
    ap.add_argument("--traces", default=os.environ.get(
        "POWER_TRACE_DIR", os.path.join(ROOT, "sim", "power")))
    ap.add_argument("--syn", default=os.environ.get(
        "SYN_OUT", os.path.join(ROOT, "syn", "out")))
    ap.add_argument("--sweep", action="store_true",
                    help="also copy the clock gating threshold sweep")
    args = ap.parse_args()
    out = os.path.join(ROOT, "results", args.version)
    syn = os.path.abspath(args.syn)

    if not args.power_baseline:
        copy(os.path.join(ROOT, "sim", "bench.json"),
             os.path.join(out, "bench.json"))
    synth = os.path.join(out, "power", "synth") if args.power_baseline \
        else os.path.join(out, "synth")
    for block in BLOCKS:
        for d in sorted(glob.glob(os.path.join(syn, f"{block}.*.tt"))):
            s = os.path.join(d, "summary.json")
            if os.path.exists(s):
                copy(s, os.path.join(synth, os.path.basename(d) + ".json"))
        for p in sorted(glob.glob(os.path.join(syn, "power", f"{block}.*.json"))):
            copy(p, os.path.join(out, "power", os.path.basename(p)))

    for p in sorted(glob.glob(os.path.join(syn, "l1_iso.*.json"))):
        pdk = os.path.basename(p).split(".")[1]
        copy(p, os.path.join(out, f"clamps.{pdk}.json"))

    metas = {}
    for m in sorted(glob.glob(os.path.join(args.traces, "*", "meta.json"))):
        meta = json.load(open(m))
        metas[meta["workload"]] = meta
    if metas:
        dst = os.path.join(out, "power", "workloads.json")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "w") as f:
            json.dump(metas, f, indent=1, sort_keys=True)
            f.write("\n")
        print("  ", os.path.relpath(dst, ROOT))

    if args.sweep:
        for p in sorted(glob.glob(os.path.join(ROOT, "syn", "out",
                                               "clockgate_sweep.*.json"))):
            copy(p, os.path.join(out, os.path.basename(p)))

    gating = {}
    for s in sorted(glob.glob(os.path.join(ROOT, "sim", "gating", "gate1", "*",
                                           "stats.json"))):
        gating[os.path.basename(os.path.dirname(s))] = json.load(open(s))
    if gating and not args.power_baseline:
        dst = os.path.join(out, "gating.json")
        with open(dst, "w") as f:
            json.dump(gating, f, indent=1, sort_keys=True)
            f.write("\n")
        print("  ", os.path.relpath(dst, ROOT))

    sleep = os.path.join(ROOT, "sim", "power_gating", "stats.json")
    if os.path.exists(sleep) and not args.power_baseline:
        copy(sleep, os.path.join(out, "sleep.json"))
    policy = os.path.join(ROOT, "sim", "sleep_policy", "stats.json")
    if os.path.exists(policy) and not args.power_baseline:
        copy(policy, os.path.join(out, "policy.json"))


if __name__ == "__main__":
    main()
