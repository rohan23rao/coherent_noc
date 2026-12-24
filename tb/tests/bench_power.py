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
from tbutil import step, u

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

# The always-on logic that power gating adds to tile 0. Only there when the
# design is built with PWR_GATE_EN = 1.
PWR_BLOCKS = {
    "pwr_ctrl": (RTL_DIR / "pwr" / "pwr_ctrl.sv",
                 lambda d: d.gen_tile[0].u_tile.gen_pwr.u_pwr),
    "l1_iso": (RTL_DIR / "pwr" / "l1_iso.sv",
               lambda d: d.gen_tile[0].u_tile.gen_pwr.u_l1_iso),
    "sleep_policy": (RTL_DIR / "pwr" / "sleep_policy.sv",
                     lambda d: d.gen_tile[0].u_tile.gen_pwr.u_policy),
}
PWR_GATE_EN = int(os.environ.get("PWR_GATE_EN", "1"))
SW_DELAY = 8            # cycles from the switch enable to its acknowledge
PWR_CLK_OFF, PWR_OFF, PWR_RUN = 4, 8, 0
PWR_QUIESCE, PWR_DRAIN = 1, 3
COH_MSG_W = 296         # coh_pkg::COH_MSG_W; the type is the top 5 bits
VN0_NAMES = {0: "GetS", 1: "GetM", 2: "PutS", 3: "PutM", 4: "PutE"}
SLEEP_TO_W = 20         # coh_pkg::SLEEP_TO_W
# what an oracle that knows when the next request comes does with it: it
# starts the wake this many cycles early, so the L1 is in RUN on time
ORACLE_WAKE = 5 + SW_DELAY + 1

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
        # the controller stops the L1's clock from outside the L1
        runs = ({"l1_cache": dut.gen_tile[0].u_tile.gen_pwr.u_pwr.l1_clk_en_o}
                if PWR_GATE_EN else {})
        self.traces = [
            PortTrace(inst(dut), rtl, block,
                      os.path.join(OUT_DIR, name, f"{block}.trace"),
                      clock_runs=runs.get(block))
            for block, (rtl, inst) in BLOCKS.items()]
        if PWR_GATE_EN:
            tile = dut.gen_tile[0].u_tile
            dark = {"l1_iso": lambda: bool(tile.l1_off.value)}
            self.traces += [
                PortTrace(inst(dut), rtl, block,
                          os.path.join(OUT_DIR, name, f"{block}.trace"),
                          dark=dark.get(block), lit=("iso_i",))
                for block, (rtl, inst) in PWR_BLOCKS.items()]
        self.marks = {}
        # what tile 0's power controller did, for the policy runs
        self.pwr = {"off_cycles": 0, "not_run_cycles": 0, "sleeps": 0,
                    "taken_back": 0}
        self._pwr_last = PWR_RUN
        # what tile 0's L1 asked the banks for, by message type, and how long
        # each burst waited for its first response
        self.l1 = dut.gen_tile[0].u_tile.u_l1
        self.requests = dict.fromkeys(VN0_NAMES.values(), 0)
        self.requests_at = {}
        self.first_response = []
        self._watch = None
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
        if PWR_GATE_EN:
            st = int(self.dut.pwr_state_o.value) & 0xF
            self.pwr["off_cycles"] += st == PWR_OFF
            self.pwr["not_run_cycles"] += st != PWR_RUN
            if st != self._pwr_last:
                self.pwr["sleeps"] += st == PWR_OFF
                self.pwr["taken_back"] += (st == PWR_RUN and
                                           self._pwr_last in (1, 2, 3))
                self._pwr_last = st
            # the L1's outputs mean something from RUN to DRAIN only
            if st <= PWR_DRAIN and int(self.l1.vn0_valid_o.value) \
                    and int(self.l1.vn0_ready_i.value):
                kind = int(self.l1.vn0_msg_o.value) >> (COH_MSG_W - 5)
                self.requests[VN0_NAMES[kind]] += 1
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
        if self._watch and self.done > self._watch[1]:
            self.first_response.append(self.cycle - self._watch[0])
            self._watch = None

    def watch_first_response(self):
        """Time the next response from now, from any core."""
        self._watch = (self.cycle, self.done)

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
        self.requests_at[label] = dict(self.requests)

    def finish(self):
        for t in self.traces:
            t.close()
        meta = {"workload": self.name, "cycles": self.traces[0].cycles,
                "ops": self.done, "marks": self.marks, "seed": SEED,
                "ops_by_tile": self.ops_by_tile,
                "array_accesses": self.accesses,
                "array_accesses_at": self.accesses_at}
        if PWR_GATE_EN:
            meta["power_states"] = self.pwr
            meta["l1_requests_at"] = self.requests_at
        if self.first_response:
            meta["first_response_cycles"] = self.first_response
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
                "core_be_i", "core_tag_i", "sleep_req_i", "sleep_timeout_i"):
        getattr(dut, sig).value = 0
    dut.sw_delay_i.value = SW_DELAY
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


GAPS = (100, 1_000, 10_000, 100_000, 0)


async def _bursty(dut, name, timeout=0, oracle=()):
    """Bursts on all four cores with idle gaps of 100, 1k, 10k and 100k cycles.

    timeout is the sleep policy's idle timeout on every tile, 0 for never.
    oracle is the set of gaps in which an oracle puts the L1s to sleep: it
    asks on the first idle cycle and starts the wake early enough for the
    L1s to be in RUN when the next burst begins.
    """
    b = await start(dut, name)
    dut.sleep_timeout_i.value = sum(timeout << (SLEEP_TO_W * t)
                                    for t in range(NUM_TILES))
    rng = random.Random(SEED)
    lines = lines_of(256)
    for i, gap in enumerate(GAPS):
        b.mark(f"burst{i}")
        push_mix(b, rng, range(NUM_TILES), lines, 400, 0.3)
        b.watch_first_response()
        await b.run_out()
        b.mark(f"idle{i}")
        if gap in oracle:
            dut.sleep_req_i.value = (1 << NUM_TILES) - 1
            await b.idle(gap - ORACLE_WAKE)
            dut.sleep_req_i.value = 0
            await b.idle(ORACLE_WAKE)
        else:
            await b.idle(gap)
    b.mark("end")
    b.finish()


@cocotb.test()
async def bursty(dut):
    """The bursts with no L1 ever switched off."""
    await _bursty(dut, "bursty")


@cocotb.test()
async def bursty_t1k(dut):
    """Every tile asks to sleep after 1,000 idle cycles."""
    await _bursty(dut, "bursty_t1k", timeout=1_000)


@cocotb.test()
async def bursty_t5k(dut):
    """Every tile asks to sleep after 5,000 idle cycles."""
    await _bursty(dut, "bursty_t5k", timeout=5_000)


@cocotb.test()
async def bursty_t20k(dut):
    """Every tile asks to sleep after 20,000 idle cycles."""
    await _bursty(dut, "bursty_t20k", timeout=20_000)


@cocotb.test()
async def bursty_oracle(dut):
    """The L1s are off for the whole 100k gap and nowhere else."""
    await _bursty(dut, "bursty_oracle", oracle=(100_000,))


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


def full_l1():
    """128 lines that fill tile 0's L1, two per set, all homed on tile 0's own
    bank. Everything a flush or a refill does then happens in the four blocks
    whose activity is recorded. A line homed on another tile costs the hops
    and that tile's bank on top, in blocks that are not recorded."""
    return [addr_of(0, s, 8 + w) for s in range(64) for w in range(2)]


async def _until_state(b, state, limit=20_000):
    start_ = b.cycle
    while u(b.dut.pwr_state_o[0]) != state:
        await b.tick()
        assert b.cycle - start_ < limit, f"{b.name}: power state {state} not reached"


async def _sleep_cycle(dut, name, fill_op, sleep):
    """Tile 0 fills its L1, then idles, with the L1 off if `sleep`, then reads
    every line again. The marks cut the run into the phases whose energy
    the break-even time is made of:

      filled .. sleep      idle, L1 awake
      sleep .. clk_off     quiesce, flush, drain
      clk_off .. off       clock off, clamp, reset, switch
      off .. wake          off
      wake .. run          switch on, clock, reset, clamp off
      run .. refilled      128 loads; misses if it slept, hits if not
      refilled .. end      idle
    """
    b = await start(dut, name)
    rng = random.Random(SEED)
    lines = full_l1()
    for a in lines:
        b.push(0, fill_op, a, b.name, rng.randrange(1 << 32))
    await b.run_out()
    b.mark("filled")
    await b.idle(500)
    b.mark("sleep")
    if sleep:
        dut.sleep_req_i.value = 1
        await _until_state(b, PWR_CLK_OFF)
        b.mark("clk_off")
        await _until_state(b, PWR_OFF)
        b.mark("off")
        await b.idle(2_000)
        b.mark("wake")
        dut.sleep_req_i.value = 0
        await _until_state(b, PWR_RUN)
    else:
        # the same number of idle cycles, cut at the same places
        b.mark("clk_off")
        b.mark("off")
        await b.idle(2_000)
        b.mark("wake")
    b.mark("run")
    for a in lines:
        b.push(0, OP_LD, a, b.name)
    await b.run_out()
    b.mark("refilled")
    await b.idle(500)
    b.mark("end")
    b.finish()


@cocotb.test()
async def sleep_dirty(dut):
    """The L1 holds 128 modified lines when it is told to sleep."""
    await _sleep_cycle(dut, "sleep_dirty", OP_ST, sleep=True)


@cocotb.test()
async def sleep_clean(dut):
    """The L1 holds 128 exclusive, unmodified lines when it is told to sleep."""
    await _sleep_cycle(dut, "sleep_clean", OP_LD, sleep=True)


@cocotb.test()
async def awake_dirty(dut):
    """sleep_dirty without the sleep: what the same requests cost awake."""
    await _sleep_cycle(dut, "awake_dirty", OP_ST, sleep=False)


@cocotb.test()
async def awake_clean(dut):
    """sleep_clean without the sleep."""
    await _sleep_cycle(dut, "awake_clean", OP_LD, sleep=False)


@cocotb.test()
async def sleep_empty(dut):
    """An L1 with nothing in it goes down and comes back."""
    b = await start(dut, "sleep_empty")
    await b.idle(500)
    b.mark("sleep")
    dut.sleep_req_i.value = 1
    await _until_state(b, PWR_CLK_OFF)
    b.mark("clk_off")
    await _until_state(b, PWR_OFF)
    b.mark("off")
    await b.idle(2_000)
    b.mark("wake")
    dut.sleep_req_i.value = 0
    await _until_state(b, PWR_RUN)
    b.mark("run")
    await b.idle(500)
    b.mark("end")
    b.finish()


WORKLOADS = ("busy_private", "busy_shared", "bursty", "one_active",
             "one_active_other", "sleeper_owns", "all_idle")
SLEEP_WORKLOADS = ("sleep_dirty", "sleep_clean", "awake_dirty", "awake_clean",
                   "sleep_empty")
POLICY_WORKLOADS = ("bursty_t1k", "bursty_t5k", "bursty_t20k", "bursty_oracle")
if PWR_GATE_EN:
    WORKLOADS += SLEEP_WORKLOADS + POLICY_WORKLOADS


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
