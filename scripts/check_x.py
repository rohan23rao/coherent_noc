#!/usr/bin/env python3
"""Four-state check that no X crosses the L1 isolation.

Converts the RTL with sv2v, with the outputs of an unpowered L1 driven to X
(PWR_OFF_X), and runs tb/fourstate/tb_iso_x.sv in Icarus Verilog twice:

  clamps     the design as it is. Must pass.
  no clamps  the clamp module compiled as wires (UPF_ISOLATION), which is
             what a flow that inserts isolation from the UPF would be given
             before it inserts anything. Must fail, or the check sees nothing.

usage: check_x.py [--out sim/fourstate]
"""

import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import check_upf  # noqa: E402

TB = os.path.join(ROOT, "tb", "fourstate", "tb_iso_x.sv")


def run(out, name, defines):
    """(passed, log) of one run."""
    v = os.path.join(out, f"{name}.v")
    cmd = ["sv2v"] + [f"-D{d}" for d in defines] + [f"--write={v}"]
    r = subprocess.run(cmd + check_upf.rtl_files() + [TB],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("sv2v failed:\n" + r.stdout + r.stderr)
    vvp = os.path.join(out, f"{name}.vvp")
    r = subprocess.run(["iverilog", "-g2012", "-o", vvp, "-s", "tb_iso_x", v],
                       capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("iverilog failed:\n" + (r.stdout + r.stderr)[-3000:])
    r = subprocess.run(["vvp", "-n", vvp], capture_output=True, text=True)
    log = r.stdout + r.stderr
    with open(os.path.join(out, f"{name}.log"), "w") as f:
        f.write(log)
    return bool(re.search(r"^X-CHECK PASS$", log, re.M)), log


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "sim", "fourstate"))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    ok, log = run(a.out, "clamps", ["PWR_OFF_X"])
    print("".join(ln + "\n" for ln in log.splitlines() if ln.startswith("X-CHECK")), end="")
    if not ok:
        raise SystemExit("with the clamps in place an X crossed the isolation")

    ok, log = run(a.out, "no_clamps", ["PWR_OFF_X", "UPF_ISOLATION"])
    fails = [ln for ln in log.splitlines() if ln.startswith("X-CHECK FAIL")]
    if ok or not fails:
        raise SystemExit("with the clamps removed the check still passed: "
                         "it cannot see an X")
    print(f"without the clamps: {fails[0]}")
    print(fails[-1])
    print("four-state check: no X crosses the isolation, and the check fails "
          "when the clamps are taken out")


if __name__ == "__main__":
    main()
