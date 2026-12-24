"""A power controller that is never asked to sleep must be invisible.

The cases of test_clock_gating.py run twice on system_top from the same
seed, with PWR_GATE_EN = 0 and with PWR_GATE_EN = 1, the sleep requests held
low. Both runs record, on every cycle, every port of system_top and every
port of the L1, the directory bank, the network interface and the router of
every tile. The two sets of traces have to be identical.

With the controller in RUN the clamps pass everything, the L1 clock gate is
open and no request is held back, so no cycle may be added anywhere.
"""

import json
import os
import sys

from runner import SIM_DIR, TEST_DIR, run

if str(TEST_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_DIR))

from bench_system import NUM_TILES, PARAMS, _sources
from models.porttrace import first_difference
from test_clock_gating import CASES

OUT_ROOT = SIM_DIR / "pwr_invisible"


def _simulate(pg):
    os.environ["GATING_RUN"] = "1"
    os.environ["GATING_TRACE_DIR"] = str(OUT_ROOT / f"pg{pg}")
    run(toplevel="system_top", test_module="test_clock_gating",
        sources=_sources(),
        parameters=dict(PARAMS, CLK_GATE_EN=1, PWR_GATE_EN=pg))


def test_power_controller_is_invisible_in_run():
    only = os.environ.get("COCOTB_CASE")
    cases = [c for c in CASES if not only or c == only]
    for pg in (0, 1):
        for c in cases:
            for f in (OUT_ROOT / f"pg{pg}" / c).glob("*"):
                f.unlink()
        _simulate(pg)

    for c in cases:
        off, on = OUT_ROOT / "pg0" / c, OUT_ROOT / "pg1" / c
        names = sorted(p.name for p in off.glob("*.trace"))
        assert len(names) == 1 + 4 * NUM_TILES, f"{c}: traces missing in {off}"
        for name in names:
            d = first_difference(off / name, on / name)
            assert d is None, (
                f"{c}, {name}: the power controller changes the block's "
                f"ports on cycle {d[0]}\n  without: {d[1]}\n  with:    {d[2]}")
        a = json.load(open(off / "stats.json"))
        b = json.load(open(on / "stats.json"))
        assert a["cycles"] == b["cycles"] and a["ops"] == b["ops"]
        # the clocks stop exactly as often: the L1 gate is not held open
        assert a["stopped"] == b["stopped"], (
            f"{c}: clock-stopped cycles differ: {a['stopped']} without the "
            f"controller, {b['stopped']} with it")
