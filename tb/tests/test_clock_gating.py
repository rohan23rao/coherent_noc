"""Clock gating must be invisible.

Every case runs twice on system_top from the same seed, with CLK_GATE_EN = 0
and with CLK_GATE_EN = 1. Both runs record, on every cycle, every port of
system_top and every port of the L1, the directory bank, the network
interface and the router of every tile. The two sets of traces have to be
identical: same values on the same cycle, so the cycle counts are the same
too.

The gated run also has to show that the test was worth running: each kind of
block had its clock stopped for part of the run, and every input that can
turn a clock on did so at least once while the block had nothing of its own
to do.
"""

import json
import os
import random
import sys
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

from runner import RTL_DIR, SIM_DIR, TEST_DIR, run
from tbutil import step, u

if str(TEST_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_DIR))

from bench_system import (NUM_TILES, OP_LD, OP_ST, PARAMS, Driver, _sources,
                          addr_of)
from models.porttrace import PortTrace, first_difference

OUT_ROOT = SIM_DIR / "gating"
CASES = ("test_gating_bursts", "test_gating_single_ops",
         "test_gating_back_to_back")

# The inputs that turn each block's clock on.
WAKERS = {
    "l1": ("core_req_valid_i", "vn1_valid_i", "vn2_valid_i"),
    "dir": ("vn0_valid_i", "vn2_valid_i", "mem_resp_valid_i"),
    "nic": ("l1_vn0_valid_i", "l1_vn2_valid_i", "dir_vn1_valid_i",
            "dir_vn2_valid_i", "flit_valid_i", "credit_valid_i"),
    "router": ("flit_valid_i", "credit_valid_i"),
}

# block kind -> (RTL file, module, instance of tile t)
BLOCKS = {
    "l1": (RTL_DIR / "l1" / "l1_cache.sv", "l1_cache",
           lambda d, t: d.gen_tile[t].u_tile.u_l1),
    "dir": (RTL_DIR / "l2" / "dir_ctrl.sv", "dir_ctrl",
            lambda d, t: d.gen_tile[t].u_tile.u_dir),
    "nic": (RTL_DIR / "tile" / "tile_nic.sv", "tile_nic",
            lambda d, t: d.gen_tile[t].u_tile.u_nic),
    "router": (RTL_DIR / "noc" / "router.sv", "router",
               lambda d, t: d.u_noc.gen_router[t].u_router),
}


class Bench(Driver):
    """The benchmark driver, with the traces and the clock-enable counters."""

    def __init__(self, dut, case, max_out=4):
        super().__init__(dut, max_out=max_out)
        self.gated = int(os.environ["GATING_RUN"])
        self.dir = Path(os.environ["GATING_TRACE_DIR"]) / case
        self.traces = [PortTrace(dut, RTL_DIR / "top" / "system_top.sv",
                                 "system_top", self.dir / "system_top.trace")]
        self.insts = {}
        for kind, (rtl, module, inst) in BLOCKS.items():
            for t in range(NUM_TILES):
                h = inst(dut, t)
                self.insts[(kind, t)] = h
                self.traces.append(PortTrace(h, rtl, module,
                                             self.dir / f"{kind}{t}.trace"))
        self.samples = 0
        self.stopped = {k: 0 for k in BLOCKS}     # block-cycles with no clock
        # cycles in which this input was the reason for the clock
        self.woken = {k: {w: 0 for w in WAKERS[k]} for k in BLOCKS}
        self.wakers = {key: [(w, getattr(h, w)) for w in WAKERS[key[0]]]
                       for key, h in self.insts.items()}
        self.dbg_masks = [(dut.dbg_set_i, (1 << len(dut.dbg_set_i)) - 1, 7),
                          (dut.dbg_dir_set_i, (1 << len(dut.dbg_dir_set_i)) - 1, 5),
                          (dut.dbg_dir_way_i, (1 << len(dut.dbg_dir_way_i)) - 1, 3)]

    def sample(self):
        for t in self.traces:
            t.sample()
        self.samples += 1
        if not self.gated or not u(self.dut.rst_n_o):
            return
        for key, h in self.insts.items():
            kind = key[0]
            if not u(h.clk_en):
                self.stopped[kind] += 1
            elif not u(h.busy):
                for w, sig in self.wakers[key]:
                    if u(sig):
                        self.woken[kind][w] += 1

    async def tick(self):
        self._plan()
        self._drive()
        # the debug ports read a different entry every cycle, so over a run
        # they show most of the state of every cache and directory
        for sig, mask, mul in self.dbg_masks:
            sig.value = (self.cycle * mul) & mask
        await FallingEdge(self.dut.clk)
        self.sample()
        await step(self.dut)
        self.cycle += 1
        self._collect()

    async def idle(self, cycles):
        for _ in range(cycles):
            await self.tick()

    async def run_out(self, limit=2_000_000):
        start = self.cycle
        while self.busy():
            await self.tick()
            assert self.cycle - start < limit, "did not finish"

    def finish(self):
        for t in self.traces:
            t.close()
        n = self.samples * NUM_TILES
        stats = {"cycles": self.samples, "ops": self.done,
                 "stopped": self.stopped, "woken": self.woken,
                 "stopped_share": {k: round(v / n, 4)
                                   for k, v in self.stopped.items()}}
        with open(self.dir / "stats.json", "w") as f:
            json.dump(stats, f, indent=1, sort_keys=True)
            f.write("\n")
        cocotb.log.info("%d cycles, %d ops, clock stopped: %s", self.samples,
                        self.done, stats["stopped_share"])


async def start(dut, case, holds=None):
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for sig in ("core_req_valid_i", "core_op_i", "core_addr_i", "core_wdata_i",
                "core_be_i", "core_tag_i", "dbg_set_i", "dbg_dir_set_i",
                "dbg_dir_way_i"):
        getattr(dut, sig).value = 0
    for i, sig in enumerate(("hold_vn0_i", "hold_vn1_i", "hold_vn2_i",
                             "hold_vn2_dir_i")):
        v = 0
        for t in range(NUM_TILES):
            v |= (holds[i][t] if holds else 0) << (8 * t)
        getattr(dut, sig).value = v
    b = Bench(dut, case)
    dut.arst_n.value = 0
    for _ in range(3):
        await FallingEdge(dut.clk)
        b.sample()
        await step(dut)
    dut.arst_n.value = 1
    for _ in range(3):
        await FallingEdge(dut.clk)
        b.sample()
        await step(dut)
    return b


def lines_of(n, first_tag=20):
    return [addr_of(i % 4, (i // 4) % 64, first_tag + i // 256) for i in range(n)]


@cocotb.test()
async def test_gating_bursts(dut):
    """Bursts of random loads and stores on all four cores over shared and
    private lines, with idle gaps of 0 to 400 cycles between them, and a
    different message hold on every tile."""
    rng = random.Random(21)
    holds = [[rng.randrange(4) for _ in range(NUM_TILES)] for _ in range(4)]
    b = await start(dut, "test_gating_bursts", holds)
    shared = lines_of(48)
    private = [lines_of(160, first_tag=24 + t) for t in range(NUM_TILES)]
    for _ in range(40):
        for t in range(NUM_TILES):
            for _ in range(rng.randrange(0, 40)):
                pool = shared if rng.random() < 0.5 else private[t]
                a = rng.choice(pool) + 4 * rng.randrange(8)
                op = OP_ST if rng.random() < 0.4 else OP_LD
                b.push(t, op, a, "x", rng.randrange(1 << 32))
        await b.run_out()
        await b.idle(rng.choice((0, 1, 2, 3, 5, 8, 20, 60, 400)))
    await b.idle(300)
    b.finish()


@cocotb.test()
async def test_gating_single_ops(dut):
    """One operation at a time, each started only after every clock has had
    time to stop. Every message then arrives at a block that is off: requests,
    forwards to an idle owner, invalidations of idle sharers, evictions."""
    rng = random.Random(22)
    b = await start(dut, "test_gating_single_ops")
    # three lines per set in a two-way cache, so there are evictions as well
    lines = [addr_of(bank, s, 30 + k) for bank in range(4) for s in (3, 9)
             for k in range(3)]
    for _ in range(320):
        t = rng.randrange(NUM_TILES)
        op = OP_ST if rng.random() < 0.5 else OP_LD
        b.push(t, op, rng.choice(lines) + 4 * rng.randrange(8), "x",
               rng.randrange(1 << 32))
        await b.run_out()
        await b.idle(rng.randrange(30, 60))
    b.finish()


@cocotb.test()
async def test_gating_back_to_back(dut):
    """No gaps: four requests outstanding per core on sixteen contended
    lines. The clocks are on most of the time and a block that does stop
    stops for a cycle or two, which is where an enable that is one cycle
    late would show."""
    rng = random.Random(23)
    b = await start(dut, "test_gating_back_to_back")
    lines = lines_of(16, first_tag=40)
    for t in range(NUM_TILES):
        for _ in range(1500):
            op = OP_ST if rng.random() < 0.5 else OP_LD
            b.push(t, op, rng.choice(lines) + 4 * rng.randrange(8), "x",
                   rng.randrange(1 << 32))
    await b.run_out()
    await b.idle(100)
    b.finish()


def _simulate(gate):
    os.environ["GATING_RUN"] = str(gate)
    os.environ["GATING_TRACE_DIR"] = str(OUT_ROOT / f"gate{gate}")
    run(toplevel="system_top", test_module="test_clock_gating",
        sources=_sources(), parameters=dict(PARAMS, CLK_GATE_EN=gate))


def test_clock_gating():
    only = os.environ.get("COCOTB_CASE")
    cases = [c for c in CASES if not only or c == only]
    for gate in (0, 1):
        for c in cases:
            for f in (OUT_ROOT / f"gate{gate}" / c).glob("*"):
                f.unlink()
        _simulate(gate)

    for c in cases:
        off, on = OUT_ROOT / "gate0" / c, OUT_ROOT / "gate1" / c
        names = sorted(p.name for p in off.glob("*.trace"))
        assert len(names) == 1 + 4 * NUM_TILES, f"{c}: traces missing in {off}"
        for name in names:
            d = first_difference(off / name, on / name)
            assert d is None, (
                f"{c}, {name}: gating changes the block's ports on cycle "
                f"{d[0]}\n  free-running: {d[1]}\n  gated:        {d[2]}")
        stats = json.load(open(on / "stats.json"))
        assert stats["cycles"] == json.load(open(off / "stats.json"))["cycles"]
        for kind in BLOCKS:
            for w, n in stats["woken"][kind].items():
                assert n > 0 or c == "test_gating_back_to_back", (
                    f"{c}: {w} never turned on the clock of a stopped {kind}")
            if c != "test_gating_back_to_back":
                assert stats["stopped_share"][kind] > 0.05, (
                    f"{c}: the {kind} clocks were stopped only "
                    f"{stats['stopped_share'][kind]:.1%} of the time")
