"""Workloads for the power flow. Not a correctness test.

Each workload runs in its own simulation from reset and records, for tile 0,
every port of the L1, the directory bank, the network interface and the
router on every cycle (models/porttrace.py). syn/power.py replays those
traces into the mapped netlists.

Run one with `make power-trace WORKLOAD=<name>`, or all with
`make power-trace`. Traces go to sim/power/<workload>/.
"""

import json
import os
import random

import sys

import cocotb
import pytest
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge

from runner import REPO_ROOT, RTL_DIR, TEST_DIR, run

# pytest collects this file without tb/tests on the path
if str(TEST_DIR) not in sys.path:
    sys.path.insert(0, str(TEST_DIR))

from bench_system import (NUM_TILES, OP_LD, OP_ST, PARAMS, Driver, _sources,
                          addr_of)
from models.porttrace import PortTrace
from tbutil import step

OUT_DIR = os.environ.get("POWER_TRACE_DIR", str(REPO_ROOT / "sim" / "power"))
SEED = 7

# block name -> (RTL file, path below system_top for tile 0)
BLOCKS = {
    "l1_cache": (RTL_DIR / "l1" / "l1_cache.sv",
                 lambda d: d.gen_tile[0].u_tile.u_l1),
    "dir_ctrl": (RTL_DIR / "l2" / "dir_ctrl.sv",
                 lambda d: d.gen_tile[0].u_tile.u_dir),
    "tile_nic": (RTL_DIR / "tile" / "tile_nic.sv",
                 lambda d: d.gen_tile[0].u_tile.u_nic),
    "router": (RTL_DIR / "noc" / "router.sv",
               lambda d: d.u_noc.gen_router[0].u_router),
}

# The line-data arrays of tile 0. They are black boxes in synthesis, so their
# power is not in the report; the accesses are counted here for the separate
# sensitivity table.
ARRAYS = {
    "l1": lambda d: [d.gen_tile[0].u_tile.u_l1.gen_way[w].u_data
                     for w in range(2)],
    "l2": lambda d: [d.gen_tile[0].u_tile.u_dir.u_l2.gen_way[w].u_data
                     for w in range(8)],
}


class Bench(Driver):
    """The benchmark driver, sampling the port traces once per cycle."""

    def __init__(self, dut, name, max_out=4):
        super().__init__(dut, max_out=max_out)
        self.name = name
        self.traces = [
            PortTrace(inst(dut), rtl, block,
                      os.path.join(OUT_DIR, name, f"{block}.trace"))
            for block, (rtl, inst) in BLOCKS.items()]
        self.marks = {}
        self.arrays = {k: f(dut) for k, f in ARRAYS.items()}
        self.accesses = {k: {"read": 0, "write": 0} for k in ARRAYS}
        self.accesses_at = {}
        self.ops_by_tile = [0] * NUM_TILES

    def push(self, tile, op, addr, cls=None, wdata=0):
        super().push(tile, op, addr, cls, wdata)
        self.ops_by_tile[tile] += 1

    def sample(self):
        for t in self.traces:
            t.sample()
        for k, insts in self.arrays.items():
            for a in insts:
                if int(a.en_i.value):
                    self.accesses[k]["write" if int(a.we_i.value) else "read"] += 1

    async def tick(self):
        self._plan()
        self._drive()
        await FallingEdge(self.dut.clk)
        self.sample()
        await step(self.dut)
        self.cycle += 1
        self._collect()

    async def idle(self, cycles):
        for _ in range(cycles):
            await self.tick()

    async def run_out(self, limit=4_000_000):
        start = self.cycle
        while self.busy():
            await self.tick()
            assert self.cycle - start < limit, f"{self.name} did not finish"

    def mark(self, label):
        """Name the current cycle, so a window of the trace can be measured."""
        self.marks[label] = self.traces[0].cycles
        self.accesses_at[label] = {k: dict(v) for k, v in self.accesses.items()}

    def finish(self):
        for t in self.traces:
            t.close()
        meta = {"workload": self.name, "cycles": self.traces[0].cycles,
                "ops": self.done, "marks": self.marks, "seed": SEED,
                "ops_by_tile": self.ops_by_tile,
                "array_accesses": self.accesses,
                "array_accesses_at": self.accesses_at}
        with open(os.path.join(OUT_DIR, self.name, "meta.json"), "w") as f:
            json.dump(meta, f, indent=1, sort_keys=True)
            f.write("\n")
        cocotb.log.info("%s: %d cycles, %d ops", self.name, meta["cycles"],
                        meta["ops"])


async def start(dut, name):
    """Reset with the traces already running: the replay starts at cycle 0."""
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    for sig in ("hold_vn0_i", "hold_vn1_i", "hold_vn2_i", "hold_vn2_dir_i",
                "dbg_set_i", "dbg_dir_set_i", "dbg_dir_way_i",
                "core_req_valid_i", "core_op_i", "core_addr_i", "core_wdata_i",
                "core_be_i", "core_tag_i"):
        getattr(dut, sig).value = 0
    b = Bench(dut, name)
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


def lines_of(n, first_tag=8):
    return [addr_of(i % 4, (i // 4) % 64, first_tag + i // 256) for i in range(n)]


def push_mix(b, rng, tiles, lines, ops_per_tile, store_prob):
    for t in tiles:
        for _ in range(ops_per_tile):
            a = rng.choice(lines) + 4 * rng.randrange(8)
            op = OP_ST if rng.random() < store_prob else OP_LD
            b.push(t, op, a, b.name, rng.randrange(1 << 32))


@cocotb.test()
async def busy_private(dut):
    """Four cores, random over 512 lines, 30% stores: misses and evictions."""
    b = await start(dut, "busy_private")
    push_mix(b, random.Random(SEED), range(NUM_TILES), lines_of(512), 5000, 0.3)
    await b.run_out()
    b.finish()


@cocotb.test()
async def busy_shared(dut):
    """Four cores, random over 16 lines, 50% stores: ownership moving."""
    b = await start(dut, "busy_shared")
    push_mix(b, random.Random(SEED), range(NUM_TILES), lines_of(16), 5000, 0.5)
    await b.run_out()
    b.finish()


@cocotb.test()
async def bursty(dut):
    """Bursts on all four cores with idle gaps of 100, 1k, 10k and 100k cycles."""
    b = await start(dut, "bursty")
    rng = random.Random(SEED)
    lines = lines_of(256)
    for i, gap in enumerate((100, 1_000, 10_000, 100_000, 0)):
        b.mark(f"burst{i}")
        push_mix(b, rng, range(NUM_TILES), lines, 400, 0.3)
        await b.run_out()
        b.mark(f"idle{i}")
        await b.idle(gap)
    b.finish()


async def _one_active(dut, name, active):
    b = await start(dut, name)
    push_mix(b, random.Random(SEED), [active], lines_of(512), 5000, 0.3)
    await b.run_out()
    b.finish()


@cocotb.test()
async def one_active(dut):
    """Tile 0 runs alone. The recorded tile is the busy one."""
    await _one_active(dut, "one_active", 0)


@cocotb.test()
async def one_active_other(dut):
    """Tile 1 runs alone. The recorded tile is idle, but its bank is home to
    a quarter of tile 1's lines and its router carries tile 1's traffic."""
    await _one_active(dut, "one_active_other", 1)


@cocotb.test()
async def sleeper_owns(dut):
    """Tile 0 writes 96 lines and goes idle. Tile 1 then reads all of them,
    so every read has to be served by the idle tile."""
    b = await start(dut, "sleeper_owns")
    rng = random.Random(SEED)
    lines = lines_of(96)
    for a in lines:
        b.push(0, OP_ST, a, b.name, rng.randrange(1 << 32))
    await b.run_out()
    b.mark("idle")
    await b.idle(2_000)
    b.mark("reads")
    for a in lines:
        b.push(1, OP_LD, a, b.name)
    await b.run_out()
    b.mark("end")
    await b.idle(200)
    b.finish()


@cocotb.test()
async def all_idle(dut):
    """Reset, then nothing."""
    b = await start(dut, "all_idle")
    await b.idle(5_000)
    b.finish()


WORKLOADS = ("busy_private", "busy_shared", "bursty", "one_active",
             "one_active_other", "sleeper_owns", "all_idle")


@pytest.mark.bench
@pytest.mark.parametrize("workload", WORKLOADS)
def test_bench_power(workload):
    want = os.environ.get("WORKLOAD")
    if want and want != workload:
        pytest.skip("not selected")
    os.environ["COCOTB_CASE"] = workload
    try:
        run(toplevel="system_top", test_module="bench_power",
            sources=_sources(), parameters=PARAMS)
    finally:
        del os.environ["COCOTB_CASE"]
