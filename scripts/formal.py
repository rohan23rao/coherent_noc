#!/usr/bin/env python3
"""Run the formal proofs with SymbiYosys.

  pwr_ctrl   order of the power controls, legal transitions, bounded wake
  clk_gate   the gated clock has no glitch and is a whole pulse or none
  sleep_policy  asks after the timeout and not before, 0 means never, a
             core request takes the request away, held while not in RUN

The RTL goes through sv2v first (the open-source yosys front end does not
read the package), with the property module from formal/ next to it.

usage: formal.py [--out sim/formal] [--rtl <tree>] [target ...]
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
RTL = os.path.join(ROOT, "rtl")
FORMAL = os.path.join(ROOT, "formal")

TARGETS = {
    "pwr_ctrl": ["pkg/coh_pkg.sv", "pwr/pwr_ctrl.sv"],
    "clk_gate": ["lib/clk_gate.sv"],
    "sleep_policy": ["lib/clk_gate.sv", "pwr/sleep_policy.sv"],
}


def run(name, out, rtl=RTL):
    """(status of each task, assertions, covers, covers reached, log)"""
    work = os.path.join(out, name)
    os.makedirs(work, exist_ok=True)
    v = os.path.join(work, f"{name}.v")
    srcs = [os.path.join(rtl, s) for s in TARGETS[name]]
    props = os.path.join(FORMAL, f"{name}_props.sv")
    # keep the assertions of the property module; the RTL's own are for
    # simulation and are compiled out
    r = subprocess.run(["sv2v", "-DSYNTHESIS", "--exclude=Assert",
                        f"--write={v}"] + srcs + [props],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("sv2v failed:\n" + r.stdout + r.stderr)
    shutil.copy(os.path.join(FORMAL, f"{name}.sby"), work)
    r = subprocess.run(["sby", "-f", f"{name}.sby"], cwd=work,
                       capture_output=True, text=True)
    log = r.stdout + r.stderr
    with open(os.path.join(work, "sby.log"), "w") as f:
        f.write(log)
    text = open(v).read()
    n_assert = len(re.findall(r"\bassert\s*\(", text))
    n_cover = len(re.findall(r"\bcover\s*\(", text))
    res = {}
    for task in ("prove", "cover"):
        m = re.search(r"%s_%s\] DONE \((\w+)," % (name, task), log)
        res[task] = m.group(1) if m else "ERROR"
    reached = len(set(re.findall(
        r"Reached cover statement in step \d+ at \S+ (\S+)", log)))
    return res, n_assert, n_cover, reached, log


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "sim", "formal"))
    ap.add_argument("--rtl", default=RTL,
                    help="RTL tree to prove, for trying a broken copy")
    ap.add_argument("targets", nargs="*", default=sorted(TARGETS))
    a = ap.parse_args()
    if not shutil.which("sby"):
        raise SystemExit("sby (SymbiYosys) is not on the PATH")
    bad = 0
    for name in a.targets:
        res, n_assert, n_cover, reached, log = run(name, a.out, a.rtl)
        ok = (res["prove"] == "PASS" and res["cover"] == "PASS"
              and reached == n_cover)
        bad += not ok
        print(f"{name}: {n_assert} assertions {res['prove']}, "
              f"{reached} of {n_cover} covers reached ({res['cover']})")
        if not ok:
            print(log[-3000:])
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
